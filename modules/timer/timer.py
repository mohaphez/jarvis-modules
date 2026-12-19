#!/usr/bin/python3 -I
"""Independent local Timer service and versioned Jarvis local-actions module."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

type RequestId = int | str
type Json = dict[str, Any]

CONTRACT = "jarvis.local-actions/1"
MODULE_ID = "timer"
MODULE_VERSION = "0.3.0"
MAX_SECONDS = 86_400
MAX_TITLE = 80
MAX_TITLE_BYTES = 320
SOUNDS = ("chime", "bell", "off")
WIRE_RESULT_BUDGET = 6000
MAX_PAGE_LIMIT = 8
MAX_TIMERS = 256
MAX_EVENTS = 512
MAX_IDEMPOTENCY = 512
MAX_FRAME_BYTES = 256 * 1024
MAX_SOCKET_FRAME = 64 * 1024
MAX_REQUESTS = 4096
MAX_SAFE_INTEGER = 9_007_199_254_740_991
SECONDS = re.compile(r"[1-9][0-9]{0,4}")
KEY = re.compile(r"[\x21-\x7e]{1,128}")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SERVICE_VERSION = 1

CONTRACT_PROPERTY = {"type": "string", "enum": [CONTRACT]}
KEY_PROPERTY = {"type": "string", "minLength": 1, "maxLength": 128}

ACTION_SCHEMAS: dict[str, Json] = {
    "timer.describe": {
        "type": "object",
        "properties": {"contract": CONTRACT_PROPERTY},
        "required": ["contract"],
        "additionalProperties": False,
    },
    "timer.start": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "seconds": {"type": "string", "minLength": 1, "maxLength": 5},
            "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE},
            "alarm": {"type": "string", "enum": ["on", "off"]},
            "sound": {"type": "string", "enum": ["chime", "bell", "off"]},
            "idempotencyKey": KEY_PROPERTY,
        },
        "required": ["contract", "seconds", "idempotencyKey"],
        "additionalProperties": False,
    },
    "timer.list": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "includeCompleted": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_LIMIT},
            "cursor": {"type": "integer", "minimum": 0, "maximum": MAX_SAFE_INTEGER},
        },
        "required": ["contract"],
        "additionalProperties": False,
    },
    "timer.status": {
        "type": "object",
        "properties": {"contract": CONTRACT_PROPERTY, "timerId": {"type": "string", "minLength": 1, "maxLength": 64}},
        "required": ["contract", "timerId"],
        "additionalProperties": False,
    },
    "timer.cancel": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "timerId": {"type": "string", "minLength": 1, "maxLength": 64},
            "idempotencyKey": KEY_PROPERTY,
        },
        "required": ["contract", "timerId", "idempotencyKey"],
        "additionalProperties": False,
    },
    "timer.events": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "after": {"type": "integer", "minimum": 0, "maximum": MAX_SAFE_INTEGER},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_LIMIT},
            "includeAcked": {"type": "boolean"},
        },
        "required": ["contract"],
        "additionalProperties": False,
    },
    "timer.ack": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "eventIds": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 64},
                "minItems": 1,
                "maxItems": 32,
            },
        },
        "required": ["contract", "eventIds"],
        "additionalProperties": False,
    },
}
TOOL_DESCRIPTIONS = {
    "timer.describe": "Describe the Timer local-actions contract and actions.",
    "timer.start": "Accept one local countdown request and return an immediate receipt.",
    "timer.list": "List local Timer records and their authoritative state.",
    "timer.status": "Read one Timer record by stable id.",
    "timer.cancel": "Cancel one pending Timer idempotently.",
    "timer.events": "Read bounded progress and terminal events for reconciliation.",
    "timer.ack": "Acknowledge delivered local events.",
}


class Phase:
    NEW = 0
    INITIALIZING = 1
    READY = 2


def iso_now(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def reject_constant(_value: str) -> Any:
    raise ValueError("non-finite number")


def bounded_printable(value: object, maximum: int, minimum: int = 1) -> bool:
    return (
        isinstance(value, str)
        and minimum <= len(value) <= maximum
        and all(0x20 <= ord(ch) <= 0x7e for ch in value)
    )


def bounded_title(value: object) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_TITLE:
        return False
    if len(value.encode("utf-8")) > MAX_TITLE_BYTES:
        return False
    return all(not unicodedata.category(ch).startswith("C") for ch in value)


def valid_key(value: object) -> bool:
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def canonical_hash(action: str, arguments: Json) -> str:
    clean = {key: value for key, value in arguments.items() if key != "contract"}
    text = json.dumps([action, clean], sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def status_receipt(action: str, *, accepted: bool, state: str, code: str | None = None, **fields: Any) -> Json:
    receipt: Json = {
        "contract": CONTRACT,
        "module": MODULE_ID,
        "moduleVersion": MODULE_VERSION,
        "action": action,
        "accepted": accepted,
        "state": state,
    }
    if code is not None:
        receipt["code"] = code
    for key, value in fields.items():
        if value is not None:
            receipt[key] = value
    return receipt


SOUND_PATTERNS: dict[str, tuple[tuple[int, float], ...]] = {
    "chime": ((740.0, 0.11), (0.0, 0.05), (1480.0, 0.17)),
    "bell": ((1200.0, 0.09), (0.0, 0.08), (1600.0, 0.14), (0.0, 0.08), (1200.0, 0.10)),
}
SOUND_RATE = 48000
SOUND_PEAK = 5000
SOUND_TIMEOUT_SECONDS = 2.0


def tone_pcm(sound: str) -> bytes:
    """Fixed bounded generated PCM (mono signed 16-bit 48 kHz) for one sound choice."""
    if sound not in SOUND_PATTERNS:
        return b""
    samples: list[int] = []
    phase = 0.0
    for frequency, duration in SOUND_PATTERNS[sound]:
        count = int(SOUND_RATE * duration)
        if frequency == 0.0:
            samples.extend([0] * count)
            continue
        for index in range(count):
            envelope = min(1.0, index / 48.0, (count - index) / 96.0)
            samples.append(int(SOUND_PEAK * envelope * math.sin(phase)))
            phase += (math.pi * 2.0 * frequency) / SOUND_RATE
    if len(samples) > SOUND_RATE:
        samples = samples[:SOUND_RATE]
    return struct.pack("<" + "h" * len(samples), *samples)


def play_standalone_sound(sound: str) -> tuple[bool, str]:
    """Play one fixed sound through the safe fixed pw-cat invocation, bounded in time."""
    pcm = tone_pcm(sound)
    if not pcm:
        return False, "invalid_sound"
    player = shutil.which("pw-cat")
    if player is None:
        return False, "player_unavailable"
    environment: dict[str, str] = {}
    for name in ("XDG_RUNTIME_DIR", "PIPEWIRE_RUNTIME_DIR", "PIPEWIRE_REMOTE"):
        value = os.environ.get(name)
        if value:
            environment[name] = value
    args = [
        player, "--playback", "--raw", "--format=s16", "--rate=48000", "--channels=1",
        "--latency=20ms", "--media-role=Communication", "-",
    ]
    try:
        completed = subprocess.run(
            args, input=pcm, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=SOUND_TIMEOUT_SECONDS, check=False, env=environment, close_fds=True,
        )
    except subprocess.TimeoutExpired:
        return False, "playback_timeout"
    except OSError:
        return False, "playback_failed"
    return (True, "played") if completed.returncode == 0 else (False, "playback_failed")


@dataclass(frozen=True)
class TimerRecord:
    timer_id: str
    title: str | None
    seconds: int
    alarm: str
    sound: str
    idempotency_key: str
    status: str
    started_ms: int
    deadline_ms: int
    elapsed_ms: int | None
    cancelled_ms: int | None

    def view(self, now_wall_ms: int, running_mono: float | None, now_mono: float, deadline_mono: float | None) -> Json:
        remaining: int | None = None
        if self.status == "pending":
            if running_mono is not None and deadline_mono is not None:
                remaining = max(0, math.ceil(deadline_mono - now_mono))
            else:
                remaining = max(0, math.ceil((self.deadline_ms - now_wall_ms) / 1000.0))
        result: Json = {
            "id": self.timer_id,
            "title": self.title,
            "seconds": str(self.seconds),
            "alarm": self.alarm,
            "sound": self.sound,
            "status": self.status,
            "startedAt": iso_now(self.started_ms),
            "deadlineAt": iso_now(self.deadline_ms),
            "remainingSeconds": remaining,
        }
        if self.elapsed_ms is not None:
            result["elapsedAt"] = iso_now(self.elapsed_ms)
        if self.cancelled_ms is not None:
            result["cancelledAt"] = iso_now(self.cancelled_ms)
        return result


class TimerState:
    """SQLite-backed authoritative Timer state, alarms and bounded event log."""

    def __init__(self, state_dir: str, *, alarm_sink_dir: str | None, external_alarms: bool):
        self.state_dir = state_dir
        self.external_alarms = external_alarms
        self.alarm_sink_dir = alarm_sink_dir
        self.db_path = os.path.join(state_dir, "timer-state.sqlite3")
        self.mono_deadlines: dict[str, float] = {}
        self.emit: Callable[[Json], None] | None = None
        self._prepare_dir(state_dir)
        self._db = sqlite3.connect(self.db_path, timeout=5.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA trusted_schema = OFF")
        self._db.execute("PRAGMA secure_delete = ON")
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute("PRAGMA journal_mode = DELETE")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS timers (
              id TEXT PRIMARY KEY,
              title TEXT,
              seconds INTEGER NOT NULL,
              alarm TEXT NOT NULL CHECK(alarm IN ('on','off')),
              sound TEXT NOT NULL CHECK(sound IN ('chime','bell','off')),
              idempotency_key TEXT NOT NULL,
              status TEXT NOT NULL CHECK(status IN ('pending','elapsed','cancelled')),
              started_ms INTEGER NOT NULL,
              deadline_ms INTEGER NOT NULL,
              elapsed_ms INTEGER,
              cancelled_ms INTEGER,
              created_order INTEGER NOT NULL
            ) STRICT;
            CREATE TABLE IF NOT EXISTS idempotency (
              key TEXT PRIMARY KEY,
              action TEXT NOT NULL,
              args_hash TEXT NOT NULL,
              response TEXT NOT NULL,
              created_ms INTEGER NOT NULL
            ) STRICT;
            CREATE TABLE IF NOT EXISTS events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              event_id TEXT NOT NULL UNIQUE,
              action TEXT NOT NULL,
              timer_id TEXT,
              state TEXT NOT NULL,
              payload TEXT NOT NULL,
              created_ms INTEGER NOT NULL,
              acked INTEGER NOT NULL DEFAULT 0 CHECK(acked IN (0,1))
            ) STRICT;
            CREATE TABLE IF NOT EXISTS alarms (
              timer_id TEXT PRIMARY KEY,
              event_id TEXT NOT NULL,
              state TEXT NOT NULL CHECK(state IN ('pending','claimed','delivered','failed')),
              delivered_ms INTEGER
            ) STRICT;
            CREATE INDEX IF NOT EXISTS timers_created_order ON timers(created_order DESC);
            CREATE INDEX IF NOT EXISTS idempotency_created ON idempotency(created_ms, key);
            """
        )
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self._db.commit()
        self._recover(now_wall_ms=int(time.time() * 1000), now_mono=time.monotonic())

    @staticmethod
    def _prepare_dir(path: str) -> None:
        if not os.path.isabs(path) or os.path.normpath(path) != path or any(ord(ch) < 32 for ch in path):
            raise ValueError("unsafe_state_dir")
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
        except OSError as error:
            raise ValueError("state_unavailable") from error
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or (stat.S_IMODE(info.st_mode) & 0o077) != 0:
            raise ValueError("unsafe_state_dir")

    def close(self) -> None:
        self._db.close()

    def _recover(self, *, now_wall_ms: int, now_mono: float) -> None:
        for row in self._db.execute("SELECT id, deadline_ms FROM timers WHERE status = 'pending'"):
            remaining = max(0.0, (int(row["deadline_ms"]) - now_wall_ms) / 1000.0)
            self.mono_deadlines[str(row["id"])] = now_mono + remaining
        # A claimed standalone delivery may already have played before a crash. Never ring it
        # again; record one honest failure event and leave the claim terminal.
        for row in self._db.execute("SELECT timer_id, event_id FROM alarms WHERE state = 'claimed'").fetchall():
            timer_id = str(row["timer_id"])
            self._db.execute("UPDATE alarms SET state = 'failed', delivered_ms = ? WHERE timer_id = ?", (now_wall_ms, timer_id))
            record = self._row(timer_id)
            if record is not None:
                self._new_event(timer_id, "timer.alarm_failed", "failed", {"code": "interrupted", "seconds": str(record.seconds), "sound": record.sound}, now_wall_ms)
        self._db.commit()
        self.tick(now_wall_ms=now_wall_ms, now_mono=now_mono)

    def _row(self, timer_id: str) -> TimerRecord | None:
        row = self._db.execute("SELECT * FROM timers WHERE id = ?", (timer_id,)).fetchone()
        return self._record(row) if row is not None else None

    @staticmethod
    def _record(row: sqlite3.Row) -> TimerRecord:
        return TimerRecord(
            timer_id=str(row["id"]), title=row["title"], seconds=int(row["seconds"]), alarm=str(row["alarm"]),
            sound=str(row["sound"]), idempotency_key=str(row["idempotency_key"]),
            status=str(row["status"]), started_ms=int(row["started_ms"]), deadline_ms=int(row["deadline_ms"]),
            elapsed_ms=None if row["elapsed_ms"] is None else int(row["elapsed_ms"]),
            cancelled_ms=None if row["cancelled_ms"] is None else int(row["cancelled_ms"]),
        )

    def _view(self, record: TimerRecord, *, now_wall_ms: int, now_mono: float) -> Json:
        deadline_mono = self.mono_deadlines.get(record.timer_id)
        return record.view(now_wall_ms, deadline_mono, now_mono, deadline_mono)

    def _idempotent(self, key: str, action: str, args_hash: str) -> Json | None:
        row = self._db.execute("SELECT action, args_hash, response FROM idempotency WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if str(row["action"]) == action and str(row["args_hash"]) == args_hash:
            return json.loads(str(row["response"]))
        return status_receipt(action, accepted=False, state="refused", code="idempotency_conflict", idempotencyKey=key)

    def _store_idempotent(self, key: str, action: str, args_hash: str, response: Json, now_ms: int) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO idempotency(key, action, args_hash, response, created_ms) VALUES (?,?,?,?,?)",
            (key, action, args_hash, json.dumps(response, ensure_ascii=True, allow_nan=False, separators=(",", ":")), now_ms),
        )
        count = int(self._db.execute("SELECT COUNT(*) AS total FROM idempotency").fetchone()["total"])
        if count > MAX_IDEMPOTENCY:
            excess = count - MAX_IDEMPOTENCY
            self._db.execute(
                "DELETE FROM idempotency WHERE key IN (SELECT key FROM idempotency ORDER BY created_ms, key LIMIT ?)",
                (excess,),
            )

    def _new_event(self, timer_id: str, action: str, state: str, payload: Json, now_ms: int) -> Json:
        event_id = "ev-" + uuid.uuid4().hex
        event: Json = {
            "contract": CONTRACT,
            "eventId": event_id,
            "action": action,
            "timerId": timer_id,
            "state": state,
            "at": iso_now(now_ms),
            **payload,
        }
        self._db.execute(
            "INSERT INTO events(event_id, action, timer_id, state, payload, created_ms, acked) VALUES (?,?,?,?,?,?,0)",
            (event_id, action, timer_id, state, json.dumps(event, ensure_ascii=True, allow_nan=False, separators=(",", ":")), now_ms),
        )
        self._db.execute("DELETE FROM events WHERE seq <= (SELECT MAX(seq) - ? FROM events)", (MAX_EVENTS,))
        return event

    def _prune_timers(self) -> str | None:
        # A start adds exactly one timer. Retire its oldest finished predecessor
        # and the associated delivery claim in the same transaction.
        if self._db.execute("SELECT COUNT(*) FROM timers").fetchone()[0] < MAX_TIMERS:
            return None
        row = self._db.execute(
            "DELETE FROM timers WHERE id = (SELECT id FROM timers WHERE status != 'pending' "
            "ORDER BY created_order LIMIT 1) RETURNING id"
        ).fetchone()
        if row is None:
            return None
        alarm = self._db.execute("DELETE FROM alarms WHERE timer_id = ? RETURNING event_id", (row[0],)).fetchone()
        return str(alarm[0]) if alarm is not None else None

    def _retire_receipt(self, event_id: str | None) -> None:
        # Only the default sink belongs to Timer. Explicit exports belong to the caller.
        if event_id is None or self.alarm_sink_dir != os.path.join(self.state_dir, "alarms"):
            return
        if not re.fullmatch(r"ev-[a-f0-9]{32}", event_id):
            return
        try:
            directory = os.open(self.alarm_sink_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.unlink(f"alarm-{event_id}.json", dir_fd=directory)
            finally:
                os.close(directory)
        except OSError:
            # Cleanup must not change a committed start into an unknown result.
            pass

    def describe(self, arguments: Json) -> Json:
        if set(arguments) != {"contract"}:
            return status_receipt("timer.describe", accepted=False, state="refused", code="invalid_request")
        if arguments.get("contract") != CONTRACT:
            return status_receipt("timer.describe", accepted=False, state="refused", code="unsupported_contract")
        return status_receipt(
            "timer.describe", accepted=True, state="succeeded",
            availableActions=[
                {"name": name, "summary": TOOL_DESCRIPTIONS[name], "kind": "command" if name in {"timer.start", "timer.cancel", "timer.ack"} else "query"}
                for name in TOOL_DESCRIPTIONS
            ],
        )

    def start(self, arguments: Json, *, now_mono: float, now_wall_ms: int) -> Json:
        if set(arguments) - {"contract", "seconds", "title", "alarm", "sound", "idempotencyKey"} or arguments.get("contract") != CONTRACT:
            return status_receipt("timer.start", accepted=False, state="refused", code="invalid_request")
        key = arguments.get("idempotencyKey")
        seconds = arguments.get("seconds")
        title = arguments.get("title")
        alarm_in = arguments.get("alarm", "on")
        sound_in = arguments.get("sound")
        if sound_in is None:
            sound = "off" if alarm_in == "off" else "chime"
        elif sound_in in SOUNDS:
            sound = str(sound_in)
        else:
            sound = ""
        alarm = "off" if alarm_in == "off" or sound == "off" else "on"
        if sound == "off":
            alarm = "off"
        if (
            not valid_key(key) or not isinstance(seconds, str) or SECONDS.fullmatch(seconds) is None
            or int(seconds) < 1 or int(seconds) > MAX_SECONDS
            or (title is not None and not bounded_title(title))
            or alarm_in not in ("on", "off") or sound not in SOUNDS
        ):
            return status_receipt("timer.start", accepted=False, state="refused", code="invalid_request", idempotencyKey=key if valid_key(key) else None)
        args_hash = canonical_hash("timer.start", {"seconds": seconds, "title": title, "alarm": alarm, "sound": sound, "idempotencyKey": key})
        existing = self._idempotent(str(key), "timer.start", args_hash)
        if existing is not None:
            return existing
        if int(self._db.execute("SELECT COUNT(*) AS total FROM timers WHERE status = 'pending'").fetchone()["total"]) >= 32:
            return status_receipt("timer.start", accepted=False, state="refused", code="busy", idempotencyKey=key)
        retired = self._prune_timers()
        timer_id = "timer-" + uuid.uuid4().hex
        deadline_ms = now_wall_ms + int(seconds) * 1000
        order = int(self._db.execute("SELECT COALESCE(MAX(created_order), 0) + 1 AS next FROM timers").fetchone()["next"])
        self._db.execute(
            "INSERT INTO timers(id,title,seconds,alarm,sound,idempotency_key,status,started_ms,deadline_ms,elapsed_ms,cancelled_ms,created_order) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (timer_id, title, int(seconds), alarm, sound, str(key), "pending", now_wall_ms, deadline_ms, None, None, order),
        )
        self.mono_deadlines[timer_id] = now_mono + int(seconds)
        event = self._new_event(timer_id, "timer.started", "pending", {"seconds": seconds, "title": title, "alarm": alarm, "sound": sound, "idempotencyKey": key}, now_wall_ms)
        record = self._row(timer_id)
        assert record is not None
        receipt = status_receipt(
            "timer.start", accepted=True, state="accepted", idempotencyKey=key,
            timer=self._view(record, now_wall_ms=now_wall_ms, now_mono=now_mono),
            requestId=event["eventId"],
        )
        self._store_idempotent(str(key), "timer.start", args_hash, receipt, now_wall_ms)
        self._db.commit()
        self._retire_receipt(retired)
        if self.emit is not None:
            self.emit(event)
        return receipt

    @staticmethod
    def _wire_size(value: Json) -> int:
        ascii_text = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        utf8_text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return max(len(ascii_text.encode("utf-8")), len(utf8_text.encode("utf-8")))

    def list(self, arguments: Json, *, now_mono: float, now_wall_ms: int) -> Json:
        if set(arguments) - {"contract", "includeCompleted", "limit", "cursor"} or arguments.get("contract") != CONTRACT:
            return status_receipt("timer.list", accepted=False, state="refused", code="invalid_request")
        include = arguments.get("includeCompleted", True)
        limit = arguments.get("limit", MAX_PAGE_LIMIT)
        cursor = arguments.get("cursor", MAX_SAFE_INTEGER)
        if (
            not isinstance(include, bool) or not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_LIMIT
            or not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0 or cursor > MAX_SAFE_INTEGER
        ):
            return status_receipt("timer.list", accepted=False, state="refused", code="invalid_request")
        where = "created_order < ?" + ("" if include else " AND status = 'pending'")
        rows = self._db.execute(
            f"SELECT * FROM timers WHERE {where} ORDER BY created_order DESC LIMIT ?",  # noqa: S608 fixed clauses
            (cursor, limit + 1),
        ).fetchall()
        timers: list[Json] = []
        truncated = False
        last_order = 0
        for row in rows[:limit]:
            view = self._view(self._record(row), now_wall_ms=now_wall_ms, now_mono=now_mono)
            trial = status_receipt("timer.list", accepted=True, state="succeeded", timers=[*timers, view], nextCursor=int(row["created_order"]))
            if timers and self._wire_size(trial) > WIRE_RESULT_BUDGET:
                truncated = True
                break
            timers.append(view)
            last_order = int(row["created_order"])
        has_more = truncated or len(rows) > limit
        next_cursor = last_order if has_more and timers else None
        result = status_receipt("timer.list", accepted=True, state="succeeded", timers=timers, nextCursor=next_cursor)
        if self._wire_size(result) > WIRE_RESULT_BUDGET:
            # A single bounded timer record cannot exceed the budget; fail closed if it ever does.
            return status_receipt("timer.list", accepted=False, state="refused", code="result_too_large")
        return result

    def status(self, arguments: Json, *, now_mono: float, now_wall_ms: int) -> Json:
        if set(arguments) != {"contract", "timerId"} or arguments.get("contract") != CONTRACT or not isinstance(arguments.get("timerId"), str) or len(arguments["timerId"]) > 64:
            return status_receipt("timer.status", accepted=False, state="refused", code="invalid_request")
        timer_id = str(arguments["timerId"])
        record = self._row(timer_id)
        if record is None:
            return status_receipt("timer.status", accepted=False, state="refused", code="not_found", timerId=timer_id)
        return status_receipt("timer.status", accepted=True, state="succeeded", timerId=timer_id, timer=self._view(record, now_wall_ms=now_wall_ms, now_mono=now_mono))

    def cancel(self, arguments: Json, *, now_mono: float, now_wall_ms: int) -> Json:
        if set(arguments) - {"contract", "timerId", "idempotencyKey"} or arguments.get("contract") != CONTRACT:
            return status_receipt("timer.cancel", accepted=False, state="refused", code="invalid_request")
        timer_id = arguments.get("timerId")
        key = arguments.get("idempotencyKey")
        if not isinstance(timer_id, str) or not 1 <= len(timer_id) <= 64 or not valid_key(key):
            return status_receipt("timer.cancel", accepted=False, state="refused", code="invalid_request", idempotencyKey=key if valid_key(key) else None)
        args_hash = canonical_hash("timer.cancel", {"timerId": timer_id, "idempotencyKey": key})
        existing = self._idempotent(str(key), "timer.cancel", args_hash)
        if existing is not None:
            return existing
        record = self._row(timer_id)
        if record is None:
            response = status_receipt("timer.cancel", accepted=False, state="refused", code="not_found", timerId=timer_id, idempotencyKey=key)
            self._store_idempotent(str(key), "timer.cancel", args_hash, response, now_wall_ms)
            self._db.commit()
            return response
        if record.status == "elapsed":
            response = status_receipt("timer.cancel", accepted=False, state="refused", code="already_completed", timerId=timer_id, idempotencyKey=key, timer=self._view(record, now_wall_ms=now_wall_ms, now_mono=now_mono))
            self._store_idempotent(str(key), "timer.cancel", args_hash, response, now_wall_ms)
            self._db.commit()
            return response
        if record.status == "cancelled":
            response = status_receipt("timer.cancel", accepted=True, state="succeeded", timerId=timer_id, idempotencyKey=key, timer=self._view(record, now_wall_ms=now_wall_ms, now_mono=now_mono))
            self._store_idempotent(str(key), "timer.cancel", args_hash, response, now_wall_ms)
            self._db.commit()
            return response
        changed = self._db.execute(
            "UPDATE timers SET status = 'cancelled', cancelled_ms = ? WHERE id = ? AND status = 'pending'",
            (now_wall_ms, timer_id),
        ).rowcount
        if changed != 1:
            self._db.rollback()
            return self.cancel(arguments, now_mono=now_mono, now_wall_ms=now_wall_ms)
        self.mono_deadlines.pop(timer_id, None)
        event = self._new_event(timer_id, "timer.cancelled", "cancelled", {"seconds": str(record.seconds), "title": record.title, "sound": record.sound, "idempotencyKey": key}, now_wall_ms)
        updated = self._row(timer_id)
        assert updated is not None
        response = status_receipt(
            "timer.cancel", accepted=True, state="succeeded", timerId=timer_id, idempotencyKey=key,
            timer=self._view(updated, now_wall_ms=now_wall_ms, now_mono=now_mono), requestId=event["eventId"],
        )
        self._store_idempotent(str(key), "timer.cancel", args_hash, response, now_wall_ms)
        self._db.commit()
        if self.emit is not None:
            self.emit(event)
        return response

    def events(self, arguments: Json) -> Json:
        if set(arguments) - {"contract", "after", "limit", "includeAcked"} or arguments.get("contract") != CONTRACT:
            return status_receipt("timer.events", accepted=False, state="refused", code="invalid_request")
        after = arguments.get("after", 0)
        limit = arguments.get("limit", MAX_PAGE_LIMIT)
        include_acked = arguments.get("includeAcked", False)
        if (
            not isinstance(after, int) or isinstance(after, bool) or after < 0 or after > MAX_SAFE_INTEGER
            or not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_LIMIT
            or not isinstance(include_acked, bool)
        ):
            return status_receipt("timer.events", accepted=False, state="refused", code="invalid_request")
        where = "seq > ?" + ("" if include_acked else " AND acked = 0")
        rows = self._db.execute(
            f"SELECT seq, payload FROM events WHERE {where} ORDER BY seq LIMIT ?",  # noqa: S608 fixed clause
            (after, limit + 1),
        ).fetchall()
        items: list[Json] = []
        next_after = after
        for index, row in enumerate(rows[:limit]):
            event = json.loads(str(row["payload"]))
            event["seq"] = int(row["seq"])
            trial = status_receipt("timer.events", accepted=True, state="succeeded", events=[*items, event], nextAfter=int(row["seq"]))
            if items and self._wire_size(trial) > WIRE_RESULT_BUDGET:
                next_after = int(rows[index - 1]["seq"])
                break
            items.append(event)
            next_after = int(row["seq"])
        result = status_receipt("timer.events", accepted=True, state="succeeded", events=items, nextAfter=next_after)
        if self._wire_size(result) > WIRE_RESULT_BUDGET:
            return status_receipt("timer.events", accepted=False, state="refused", code="result_too_large")
        return result

    def ack(self, arguments: Json, *, now_wall_ms: int) -> Json:
        if set(arguments) != {"contract", "eventIds"} or arguments.get("contract") != CONTRACT:
            return status_receipt("timer.ack", accepted=False, state="refused", code="invalid_request")
        ids = arguments.get("eventIds")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 32 or any(not bounded_printable(item, 64) for item in ids):
            return status_receipt("timer.ack", accepted=False, state="refused", code="invalid_request")
        count = 0
        for event_id in ids:
            row = self._db.execute("SELECT timer_id, action FROM events WHERE event_id = ?", (event_id,)).fetchone()
            if row is None:
                continue
            count += self._db.execute("UPDATE events SET acked = 1 WHERE event_id = ? AND acked = 0", (event_id,)).rowcount
            self._db.execute(
                "UPDATE alarms SET state = 'delivered', delivered_ms = ? WHERE event_id = ? AND state = 'pending'",
                (now_wall_ms, event_id),
            )
        self._db.commit()
        return status_receipt("timer.ack", accepted=True, state="succeeded", acknowledged=count)

    def _deliver_standalone_alarm(self, timer_id: str, event_id: str, record: TimerRecord, elapsed_ms: int) -> tuple[bool, str]:
        if record.alarm != "on" or record.sound == "off":
            self._db.execute("UPDATE alarms SET state = 'delivered', delivered_ms = ? WHERE timer_id = ?", (elapsed_ms, timer_id))
            return True, "silent"
        sink = self.alarm_sink_dir
        if sink is None:
            return False, "sink_unavailable"
        try:
            os.makedirs(sink, mode=0o700, exist_ok=True)
            info = os.lstat(sink)
            if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or (stat.S_IMODE(info.st_mode) & 0o077) != 0:
                return False, "sink_unavailable"
            delivery_id = "alarm-" + event_id
            path = os.path.join(sink, delivery_id + ".json")
            claim = json.dumps({
                "contract": CONTRACT, "deliveryId": delivery_id, "eventId": event_id,
                "timerId": timer_id, "title": record.title, "seconds": str(record.seconds),
                "alarm": "on", "sound": record.sound, "playback": "claimed",
                "completedAt": iso_now(elapsed_ms),
            }, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                return False, "receipt_conflict"
            try:
                view = memoryview(claim)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        return False, "sink_unavailable"
                    view = view[written:]
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            return False, "sink_unavailable"
        played, code = play_standalone_sound(record.sound)
        final = json.dumps({
            "contract": CONTRACT, "deliveryId": delivery_id, "eventId": event_id,
            "timerId": timer_id, "title": record.title, "seconds": str(record.seconds),
            "alarm": "on", "sound": record.sound, "playback": code,
            "delivered": played, "completedAt": iso_now(elapsed_ms),
        }, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            temporary = os.path.join(sink, "." + delivery_id + f".{os.getpid()}.tmp")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                view = memoryview(final)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        break
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, path)
            directory = os.open(sink, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            pass
        self._db.execute(
            "UPDATE alarms SET state = ?, delivered_ms = ? WHERE timer_id = ?",
            ("delivered" if played else "failed", elapsed_ms, timer_id),
        )
        return played, code

    def tick(self, *, now_wall_ms: int, now_mono: float) -> list[Json]:
        emitted: list[Json] = []
        for timer_id, deadline in list(self.mono_deadlines.items()):
            if deadline > now_mono:
                continue
            record = self._row(timer_id)
            if record is None or record.status != "pending":
                self.mono_deadlines.pop(timer_id, None)
                continue
            changed = self._db.execute(
                "UPDATE timers SET status = 'elapsed', elapsed_ms = ? WHERE id = ? AND status = 'pending'",
                (now_wall_ms, timer_id),
            ).rowcount
            if changed != 1:
                self.mono_deadlines.pop(timer_id, None)
                continue
            self.mono_deadlines.pop(timer_id, None)
            event = self._new_event(timer_id, "timer.elapsed", "elapsed", {
                "seconds": str(record.seconds), "title": record.title, "alarm": record.alarm,
                "sound": record.sound, "idempotencyKey": record.idempotency_key,
            }, now_wall_ms)
            standalone_delivery = record.alarm == "on" and not self.external_alarms
            if record.alarm == "on":
                self._db.execute(
                    "INSERT OR IGNORE INTO alarms(timer_id, event_id, state, delivered_ms) VALUES (?,?,?,?)",
                    (timer_id, event["eventId"], "claimed" if standalone_delivery else "pending", None),
                )
            self._db.commit()
            emitted.append(event)
            if standalone_delivery:
                delivered, code = self._deliver_standalone_alarm(timer_id, str(event["eventId"]), record, now_wall_ms)
                if not delivered:
                    self._db.execute("UPDATE alarms SET state = 'failed' WHERE timer_id = ?", (timer_id,))
                    failed = self._new_event(timer_id, "timer.alarm_failed", "failed", {
                        "code": code, "seconds": str(record.seconds), "sound": record.sound,
                    }, now_wall_ms)
                    emitted.append(failed)
                self._db.commit()
        for event in emitted:
            if self.emit is not None:
                self.emit(event)
        return emitted

    def next_deadline(self) -> float | None:
        if not self.mono_deadlines:
            return None
        return min(self.mono_deadlines.values())

    def dispatch(self, action: str, arguments: Json, *, now_mono: float, now_wall_ms: int) -> Json:
        self.tick(now_wall_ms=now_wall_ms, now_mono=now_mono)
        if action == "timer.describe":
            return self.describe(arguments)
        if action == "timer.start":
            return self.start(arguments, now_mono=now_mono, now_wall_ms=now_wall_ms)
        if action == "timer.list":
            return self.list(arguments, now_mono=now_mono, now_wall_ms=now_wall_ms)
        if action == "timer.status":
            return self.status(arguments, now_mono=now_mono, now_wall_ms=now_wall_ms)
        if action == "timer.cancel":
            return self.cancel(arguments, now_mono=now_mono, now_wall_ms=now_wall_ms)
        if action == "timer.events":
            return self.events(arguments)
        if action == "timer.ack":
            return self.ack(arguments, now_wall_ms=now_wall_ms)
        return status_receipt(str(action)[:64], accepted=False, state="refused", code="unsupported_action")


class TimerMcpServer:
    def __init__(self, state_dir: str):
        self.phase = Phase.NEW
        self.seen: set[RequestId] = set()
        self.state = TimerState(state_dir, alarm_sink_dir=None, external_alarms=True)
        self.state.emit = self.notify_event

    def send(self, message: Json) -> None:
        frame = json.dumps(message, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if os.write(1, frame) != len(frame):
            raise OSError("output backpressure")

    def result(self, request_id: RequestId, value: Json) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": value})

    def error(self, request_id: RequestId | None, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    def notify_event(self, event: Json) -> None:
        if self.phase == Phase.READY:
            self.send({"jsonrpc": "2.0", "method": "notifications/jarvis.local-actions/1.event", "params": event})

    @staticmethod
    def valid_id(value: object) -> bool:
        return (
            type(value) is int and 0 <= value <= MAX_SAFE_INTEGER
            or isinstance(value, str) and len(value) <= 128 and all(character.isprintable() for character in value)
        )

    def receive(self, line: bytes) -> None:
        try:
            message: object = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            self.error(None, -32700, "Parse error")
            return
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
            or len(message["method"]) > 128
            or set(message) - {"jsonrpc", "id", "method", "params"}
            or "id" in message and not self.valid_id(message["id"])
        ):
            self.error(None, -32600, "Invalid request")
            return
        method = str(message["method"])
        params = message.get("params", {})
        if "id" not in message:
            if method == "notifications/initialized" and params == {} and self.phase == Phase.INITIALIZING:
                self.phase = Phase.READY
            return
        request_id: RequestId = message["id"]
        if request_id in self.seen:
            return
        if len(self.seen) >= MAX_REQUESTS:
            raise OSError("request budget exhausted")
        self.seen.add(request_id)
        if method == "ping":
            if params != {}:
                self.error(request_id, -32602, "Invalid params")
            else:
                self.result(request_id, {})
        elif method == "initialize":
            self.initialize(request_id, params)
        elif self.phase != Phase.READY:
            self.error(request_id, -32600, "Not initialized")
        elif method == "tools/list":
            if params != {}:
                self.error(request_id, -32602, "Invalid params")
            else:
                self.result(request_id, {"tools": [
                    {"name": name, "inputSchema": ACTION_SCHEMAS[name]} for name in ACTION_SCHEMAS
                ]})
        elif method == "tools/call":
            self.call(request_id, params)
        else:
            self.error(request_id, -32601, "Method not found")

    def initialize(self, request_id: RequestId, params: object) -> None:
        if self.phase != Phase.NEW:
            self.error(request_id, -32600, "Already initialized")
            return
        if (
            not isinstance(params, dict)
            or set(params) != {"protocolVersion", "capabilities", "clientInfo"}
            or params["protocolVersion"] not in VERSIONS
            or not isinstance(params["capabilities"], dict)
            or not isinstance(params["clientInfo"], dict)
            or not isinstance(params["clientInfo"].get("name"), str)
            or not isinstance(params["clientInfo"].get("version"), str)
        ):
            self.error(request_id, -32602, "Invalid params")
            return
        self.phase = Phase.INITIALIZING
        self.result(request_id, {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}, "experimental": {CONTRACT: {"version": 1}}},
            "serverInfo": {"name": MODULE_ID, "version": MODULE_VERSION},
        })

    def call(self, request_id: RequestId, params: object) -> None:
        if (
            not isinstance(params, dict)
            or set(params) - {"name", "arguments", "_meta"}
            or not isinstance(params.get("name"), str)
            or not isinstance(params.get("arguments"), dict)
            or "_meta" in params and not isinstance(params["_meta"], dict)
        ):
            receipt = status_receipt("unknown", accepted=False, state="refused", code="invalid_request")
            self.result(request_id, self.tool_result(receipt))
            return
        name = str(params["name"])
        if name not in ACTION_SCHEMAS:
            receipt = status_receipt(name[:64], accepted=False, state="refused", code="unknown_action")
            self.result(request_id, self.tool_result(receipt))
            return
        arguments = params["arguments"]
        if not self.validate_schema(name, arguments):
            receipt = status_receipt(name, accepted=False, state="refused", code="invalid_request")
            self.result(request_id, self.tool_result(receipt))
            return
        try:
            receipt = self.state.dispatch(name, arguments, now_mono=time.monotonic(), now_wall_ms=int(time.time() * 1000))
        except OSError:
            raise
        except Exception:
            receipt = status_receipt(name, accepted=False, state="refused", code="storage")
        self.result(request_id, self.tool_result(receipt))

    @staticmethod
    def validate_schema(name: str, arguments: Json) -> bool:
        schema = ACTION_SCHEMAS[name]
        properties = schema["properties"]
        if set(arguments) - set(properties) or any(key not in arguments for key in schema["required"]):
            return False
        for key, value in arguments.items():
            spec = properties[key]
            kind = spec["type"]
            if kind == "string":
                if not isinstance(value, str):
                    return False
                if "enum" in spec and value not in spec["enum"]:
                    return False
                if len(value) < spec.get("minLength", 0) or len(value) > spec.get("maxLength", 10**9):
                    return False
            elif kind == "integer":
                if not isinstance(value, int) or isinstance(value, bool):
                    return False
                if value < spec.get("minimum", -10**18) or value > spec.get("maximum", 10**18):
                    return False
            elif kind == "boolean":
                if not isinstance(value, bool):
                    return False
            elif kind == "array":
                if not isinstance(value, list) or len(value) < spec.get("minItems", 0) or len(value) > spec.get("maxItems", 10**9):
                    return False
                item = spec["items"]
                if any(not isinstance(entry, str) or len(entry) < item.get("minLength", 0) or len(entry) > item.get("maxLength", 10**9) for entry in value):
                    return False
        return True

    @staticmethod
    def tool_result(receipt: Json) -> Json:
        accepted = receipt.get("accepted") is True
        return {
            "content": [{"type": "text", "text": "Timer accepted." if accepted else f"Timer refused: {receipt.get('code', 'refused')}."}],
            "structuredContent": receipt,
            "isError": not accepted,
        }

    def run(self) -> None:
        pending = bytearray()
        os.set_blocking(1, False)
        while True:
            deadline = self.state.next_deadline()
            delay = None if deadline is None else max(0.0, min(0.25, deadline - time.monotonic()))
            readable, _, _ = select.select([0], [], [], delay)
            if readable:
                chunk = os.read(0, 4096)
                if not chunk:
                    break
                pending.extend(chunk)
                while (newline := pending.find(b"\n")) >= 0:
                    if newline > MAX_FRAME_BYTES:
                        raise OSError("frame too large")
                    line = bytes(pending[:newline]).removesuffix(b"\r")
                    del pending[:newline + 1]
                    if line:
                        self.receive(line)
                if len(pending) > MAX_FRAME_BYTES:
                    raise OSError("frame too large")
            self.state.tick(now_wall_ms=int(time.time() * 1000), now_mono=time.monotonic())




class TimerService:
    def __init__(self, state_dir: str, alarm_sink_dir: str):
        self.state_dir = state_dir
        self.alarm_sink_dir = alarm_sink_dir
        self.socket_path = os.path.join(state_dir, "service.sock")
        self.pid_path = os.path.join(state_dir, "service.pid")
        self.lock_path = os.path.join(state_dir, "service.lock")
        self.state: TimerState | None = None
        self.stop_requested = False

    def run(self) -> int:
        if len(self.socket_path.encode("utf-8")) > 104:
            return 1
        lock_fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.chmod(self.lock_path, 0o600)
        except OSError:
            pass
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock_fd)
            return 0
        server: socket.socket | None = None
        try:
            # State/recovery runs only after this process owns the exclusive service lock.
            self.state = TimerState(self.state_dir, alarm_sink_dir=self.alarm_sink_dir, external_alarms=False)
            try:
                os.unlink(self.socket_path)
            except FileNotFoundError:
                pass
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(self.socket_path)
            os.chmod(self.socket_path, 0o600)
            server.listen(8)
            server.setblocking(False)
            temp_pid = self.pid_path + f".{os.getpid()}.tmp"
            with open(temp_pid, "w", encoding="ascii") as handle:
                handle.write(f"{os.getpid()}\n")
                os.fsync(handle.fileno())
            os.chmod(temp_pid, 0o600)
            os.replace(temp_pid, self.pid_path)

            def stop_signal(_signum: int, _frame: object) -> None:
                self.stop_requested = True

            signal.signal(signal.SIGTERM, stop_signal)
            signal.signal(signal.SIGINT, stop_signal)
            while not self.stop_requested:
                assert self.state is not None
                deadline = self.state.next_deadline()
                delay = 0.1 if deadline is None else max(0.0, min(0.1, deadline - time.monotonic()))
                readable, _, _ = select.select([server], [], [], delay)
                if readable:
                    try:
                        connection, _ = server.accept()
                    except OSError:
                        connection = None
                    if connection is not None:
                        self.handle(connection)
                now_mono = time.monotonic()
                now_wall_ms = int(time.time() * 1000)
                self.state.tick(now_mono=now_mono, now_wall_ms=now_wall_ms)
            return 0
        finally:
            if server is not None:
                try:
                    server.close()
                except OSError:
                    pass
            for path in (self.socket_path, self.pid_path):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            if self.state is not None:
                self.state.close()
            try:
                os.close(lock_fd)
            except OSError:
                pass
            # The lock path stays: unlinking a live lock file would let a second owner start.

    def handle(self, connection: socket.socket) -> None:
        try:
            connection.settimeout(2.0)
            data = bytearray()
            while len(data) <= MAX_SOCKET_FRAME:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                data.extend(chunk)
                if b"\n" in chunk:
                    break
            if len(data) > MAX_SOCKET_FRAME or b"\n" not in data:
                connection.sendall(json.dumps({"ok": False, "error": "invalid_request"}, separators=(",", ":")).encode() + b"\n")
                return
            try:
                request = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
            except (UnicodeError, ValueError, RecursionError):
                request = None
            if (
                not isinstance(request, dict)
                or set(request) != {"version", "action", "arguments"}
                or request.get("version") != SERVICE_VERSION
                or not isinstance(request.get("action"), str)
                or not isinstance(request.get("arguments"), dict)
            ):
                connection.sendall(json.dumps({"ok": False, "error": "invalid_request"}, separators=(",", ":")).encode() + b"\n")
                return
            action = str(request["action"])
            if action == "service.stop":
                reply: Json = {"ok": True, "receipt": {"contract": CONTRACT, "module": MODULE_ID, "action": "service.stop", "accepted": True, "state": "succeeded"}}
                self.stop_requested = True
            elif action == "service.info":
                state = self.state
                active = len(state.mono_deadlines) if state is not None else 0
                reply = {"ok": True, "receipt": {"contract": CONTRACT, "module": MODULE_ID, "moduleVersion": MODULE_VERSION, "pid": os.getpid(), "active": active}}
            else:
                if self.state is None:
                    reply = {"ok": False, "error": "unavailable"}
                else:
                    receipt = self.state.dispatch(action, request["arguments"], now_mono=time.monotonic(), now_wall_ms=int(time.time() * 1000))
                    reply = {"ok": True, "receipt": receipt}
            connection.sendall(json.dumps(reply, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n")
        except OSError:
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass


def socket_request(state_dir: str, action: str, arguments: Json) -> Json | None:
    path = os.path.join(state_dir, "service.sock")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3.0)
            client.connect(path)
            client.sendall(json.dumps({"version": SERVICE_VERSION, "action": action, "arguments": arguments}, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n")
            data = bytearray()
            while len(data) <= MAX_SOCKET_FRAME:
                chunk = client.recv(4096)
                if not chunk:
                    break
                data.extend(chunk)
                if b"\n" in chunk:
                    break
            if b"\n" not in data:
                return None
            reply = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
            return reply if isinstance(reply, dict) else None
    except (OSError, ValueError, UnicodeError):
        return None


def ensure_service(state_dir: str, alarm_sink_dir: str) -> bool:
    info = socket_request(state_dir, "service.info", {"contract": CONTRACT})
    if info is not None and info.get("ok") is True:
        return True
    script = os.path.abspath(__file__)
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            os.chdir(state_dir)
            devnull = os.open(os.devnull, os.O_RDWR)
            os.dup2(devnull, 0)
            os.dup2(devnull, 1)
            os.dup2(devnull, 2)
            if devnull > 2:
                os.close(devnull)
            os.execv(sys.executable, [sys.executable, "-I", script, "--service", "--state-dir", state_dir, "--alarm-sink-dir", alarm_sink_dir])
        except OSError:
            os._exit(1)
        os._exit(0)
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        info = socket_request(state_dir, "service.info", {"contract": CONTRACT})
        if info is not None and info.get("ok") is True:
            return True
        time.sleep(0.03)
    return False


def parse_duration(text: str) -> int | None:
    if re.fullmatch(r"[1-9][0-9]{0,4}", text):
        value = int(text)
        return value if 1 <= value <= MAX_SECONDS else None
    if not re.fullmatch(r"(?:[0-9]{1,2}h)?(?:[0-9]{1,3}m)?(?:[0-9]{1,3}s)?", text) or text == "":
        return None
    value = 0
    for match in re.finditer(r"([0-9]+)([hms])", text):
        amount = int(match.group(1))
        value += amount * {"h": 3600, "m": 60, "s": 1}[match.group(2)]
    return value if 1 <= value <= MAX_SECONDS else None


def parse_cli(argv: list[str]) -> tuple[str | None, Json, Json, bool, list[str]]:
    options: Json = {"state_dir": None, "alarm_sink_dir": None}
    flags: Json = {}
    rest: list[str] = []
    as_json = False
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--state-dir" and index + 1 < len(argv):
            options["state_dir"] = argv[index + 1]
            index += 2
        elif item == "--alarm-sink-dir" and index + 1 < len(argv):
            options["alarm_sink_dir"] = argv[index + 1]
            index += 2
        elif item == "--json":
            as_json = True
            index += 1
        elif item in ("--title", "--alarm", "--sound", "--idempotency-key") and index + 1 < len(argv):
            flags[item[2:].replace("-", "_")] = argv[index + 1]
            index += 2
        elif item in ("--all", "--active", "--completed"):
            flags[item[2:]] = True
            index += 1
        else:
            rest.append(item)
            index += 1
    return (rest[0] if rest else None), options, flags, as_json, rest[1:]


def default_state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME")
    if base and os.path.isabs(base):
        return os.path.normpath(os.path.join(base, "jarvis-timer"))
    home = os.environ.get("HOME", "")
    if os.path.isabs(home):
        return os.path.normpath(os.path.join(home, ".local", "state", "jarvis-timer"))
    raise ValueError("state_unavailable")


def print_receipt(receipt: Json, as_json: bool, command: str) -> int:
    if as_json:
        print(json.dumps(receipt, ensure_ascii=True, separators=(",", ":")))
    else:
        accepted = receipt.get("accepted") is True
        if not accepted:
            print(f"Timer refused: {receipt.get('code', 'refused')}.")
        elif command == "start":
            timer = receipt["timer"]
            title = timer.get("title")
            print(f"Started timer {timer['id']} ({title if title else 'untitled'}): {timer['seconds']} seconds, alarm {timer['alarm']}, sound {timer.get('sound', 'off')}.")
        elif command == "cancel":
            print(f"Cancelled timer {receipt['timer']['id']}.")
        elif command == "status":
            timer = receipt["timer"]
            remaining = timer.get("remainingSeconds")
            suffix = f", {remaining}s remaining" if remaining is not None else ""
            title = timer.get("title")
            print(f"{timer['id']} status={timer['status']}{suffix}" + (f" title={title}" if title else ""))
        elif command == "list":
            timers = receipt.get("timers", [])
            if not timers:
                print("No timers stored.")
            for timer in timers:
                remaining = timer.get("remainingSeconds")
                suffix = f" {remaining}s left" if remaining is not None else ""
                title = timer.get("title")
                print(f"{timer['id']} {timer['status']}{suffix} alarm={timer['alarm']} sound={timer.get('sound', 'off')} seconds={timer['seconds']}" + (f" title={title}" if title else ""))
        elif command == "completed":
            timers = receipt.get("timers", [])
            if not timers:
                print("No completed timers.")
            for timer in timers:
                title = timer.get("title")
                print(f"{timer['id']} {timer['status']} at {timer.get('elapsedAt') or timer.get('cancelledAt')}" + (f" title={title}" if title else ""))
        elif command == "events":
            for event in receipt.get("events", []):
                print(f"{event.get('seq')} {event.get('eventId')} {event.get('action')} {event.get('timerId')} {event.get('state')}")
        else:
            print(json.dumps(receipt, ensure_ascii=True, separators=(",", ":")))
    return 0 if receipt.get("accepted") is True else 1


def try_acquire_service_lock(state_dir: str) -> int | None:
    """Return an open exclusive lock fd when no service owns the directory; never unlink the lock."""
    path = os.path.join(state_dir, "service.lock")
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.chmod(path, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def fetch_pages(state_dir: str, action: str, base: Json, key: str) -> Json | None:
    arguments = dict(base)
    merged: Json | None = None
    items: list[Json] = []
    for _ in range(64):
        reply = socket_request(state_dir, action, arguments)
        if reply is None or not isinstance(reply.get("receipt"), dict):
            return None
        receipt = reply["receipt"]
        if receipt.get("accepted") is not True:
            return receipt
        page = receipt.get(key)
        if not isinstance(page, list):
            return None
        merged = receipt
        if action == "timer.list":
            items.extend(page)
            next_cursor = receipt.get("nextCursor")
            if not isinstance(next_cursor, int) or isinstance(next_cursor, bool):
                break
            arguments["cursor"] = next_cursor
        else:
            before = len(items)
            items.extend(page)
            next_after = receipt.get("nextAfter")
            if len(items) == before or not isinstance(next_after, int) or isinstance(next_after, bool) or next_after == arguments.get("after", 0):
                break
            arguments["after"] = next_after
    if merged is None:
        return None
    merged = dict(merged)
    merged[key] = items
    return merged


def cli_main(argv: list[str]) -> int:
    command, options, flags, as_json, positional = parse_cli(argv)
    if command is None:
        return mcp_main()
    state_dir = options["state_dir"]
    try:
        if state_dir is None:
            state_dir = default_state_dir()
        TimerState._prepare_dir(state_dir)
    except ValueError as error:
        print(f"Timer unusable: {error}.", file=sys.stderr)
        return 1
    alarm_sink_dir = options["alarm_sink_dir"] or os.path.join(state_dir, "alarms")
    if command == "stop":
        reply = socket_request(state_dir, "service.stop", {"contract": CONTRACT})
        if reply is None:
            stale_fd = None
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                stale_fd = try_acquire_service_lock(state_dir)
                if stale_fd is not None:
                    break
                time.sleep(0.02)
            if stale_fd is None:
                print("Timer service did not answer and its owner lock is held; nothing was removed.", file=sys.stderr)
                return 1
            try:
                for path in (os.path.join(state_dir, "service.sock"), os.path.join(state_dir, "service.pid")):
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
            finally:
                try:
                    os.close(stale_fd)
                except OSError:
                    pass
            if as_json:
                print(json.dumps({"contract": CONTRACT, "accepted": True, "state": "succeeded", "service": "not_running"}, separators=(",", ":")))
            else:
                print("Timer service was not running.")
            return 0
        receipt = reply.get("receipt", {"accepted": False})
        stopped = False
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            probe = try_acquire_service_lock(state_dir)
            if probe is not None:
                try:
                    os.close(probe)
                except OSError:
                    pass
                stopped = True
                break
            time.sleep(0.02)
        if not stopped:
            print("Timer service did not stop within the deadline; its socket and pid were left intact.", file=sys.stderr)
            return 1
        if as_json:
            print(json.dumps(receipt, ensure_ascii=True, separators=(",", ":")))
        else:
            print("Timer service stopped. Pending timers remain stored for recovery on the next start; alarms do not fire while stopped.")
        return 0 if isinstance(receipt, dict) and receipt.get("accepted") is True else 1
    if command not in ("start", "list", "status", "cancel", "completed", "events"):
        print("Usage: timer.py [--state-dir DIR] start <duration> [--title TEXT] [--alarm on|off] [--sound chime|bell|off] | list [--active|--completed] | status <id> | cancel <id> | completed [<id>] | events | stop", file=sys.stderr)
        return 2
    if not ensure_service(state_dir, alarm_sink_dir):
        print("Timer service could not start.", file=sys.stderr)
        return 1
    if command == "start":
        if not positional:
            print("Usage: timer.py start <duration> [--title TEXT] [--alarm on|off] [--sound chime|bell|off]", file=sys.stderr)
            return 2
        seconds = parse_duration(positional[0])
        if seconds is None:
            print("Invalid duration. Use 1s through 24h, for example 30, 1m, 1h30m.", file=sys.stderr)
            return 2
        key = flags.get("idempotency_key")
        if key is None:
            key = uuid.uuid4().hex
        alarm = flags.get("alarm", "on")
        sound = flags.get("sound", "off" if alarm == "off" else "chime")
        if alarm not in ("on", "off") or sound not in SOUNDS or (alarm == "off" and sound != "off"):
            print("Invalid alarm/sound. Use --alarm on with --sound chime|bell, or --alarm off/--sound off.", file=sys.stderr)
            return 2
        arguments: Json = {"contract": CONTRACT, "seconds": str(seconds), "alarm": alarm, "sound": sound, "idempotencyKey": key}
        if "title" in flags:
            if not bounded_title(flags["title"]):
                print("Invalid title. Use 1 to 80 printable Unicode characters.", file=sys.stderr)
                return 2
            arguments["title"] = flags["title"]
        reply = socket_request(state_dir, "timer.start", arguments)
        if reply is None or not isinstance(reply.get("receipt"), dict):
            print("Timer service did not answer.", file=sys.stderr)
            return 1
        return print_receipt(reply["receipt"], as_json, "start")
    if command == "list":
        arguments: Json = {"contract": CONTRACT, "includeCompleted": not flags.get("active", False), "limit": MAX_PAGE_LIMIT}
        receipt = fetch_pages(state_dir, "timer.list", arguments, "timers")
        if receipt is None:
            print("Timer service did not answer.", file=sys.stderr)
            return 1
        if flags.get("completed", False) and receipt.get("accepted"):
            receipt = {**receipt, "timers": [t for t in receipt.get("timers", []) if t.get("status") != "pending"]}
        return print_receipt(receipt, as_json, "list")
    if command == "status":
        if not positional:
            print("Usage: timer.py status <id>", file=sys.stderr)
            return 2
        reply = socket_request(state_dir, "timer.status", {"contract": CONTRACT, "timerId": positional[0]})
        if reply is None or not isinstance(reply.get("receipt"), dict):
            print("Timer service did not answer.", file=sys.stderr)
            return 1
        return print_receipt(reply["receipt"], as_json, "status")
    if command == "cancel":
        if not positional:
            print("Usage: timer.py cancel <id>", file=sys.stderr)
            return 2
        key = flags.get("idempotency_key") or uuid.uuid4().hex
        reply = socket_request(state_dir, "timer.cancel", {"contract": CONTRACT, "timerId": positional[0], "idempotencyKey": key})
        if reply is None or not isinstance(reply.get("receipt"), dict):
            print("Timer service did not answer.", file=sys.stderr)
            return 1
        return print_receipt(reply["receipt"], as_json, "cancel")
    if command == "completed":
        if positional:
            reply = socket_request(state_dir, "timer.status", {"contract": CONTRACT, "timerId": positional[0]})
            if reply is None or not isinstance(reply.get("receipt"), dict):
                print("Timer service did not answer.", file=sys.stderr)
                return 1
            return print_receipt(reply["receipt"], as_json, "status")
        receipt = fetch_pages(state_dir, "timer.list", {"contract": CONTRACT, "includeCompleted": True, "limit": MAX_PAGE_LIMIT}, "timers")
        if receipt is None:
            print("Timer service did not answer.", file=sys.stderr)
            return 1
        if receipt.get("accepted"):
            receipt = {**receipt, "timers": [t for t in receipt.get("timers", []) if t.get("status") != "pending"]}
        return print_receipt(receipt, as_json, "completed")
    receipt = fetch_pages(state_dir, "timer.events", {"contract": CONTRACT, "after": 0, "limit": MAX_PAGE_LIMIT, "includeAcked": True}, "events")
    if receipt is None:
        print("Timer service did not answer.", file=sys.stderr)
        return 1
    return print_receipt(receipt, as_json, "events")


def mcp_main() -> int:
    state_dir = os.getcwd()
    try:
        server = TimerMcpServer(state_dir)
    except Exception:
        return 1
    try:
        server.run()
    except OSError:
        return 1
    finally:
        server.state.close()
    return 0


def service_main(state_dir: str, alarm_sink_dir: str) -> int:
    try:
        os.umask(0o077)
        service = TimerService(state_dir, alarm_sink_dir)
        return service.run()
    except Exception:
        return 1


def main() -> int:
    os.umask(0o077)
    argv = sys.argv[1:]
    if "--service" in argv:
        state_dir = argv[argv.index("--state-dir") + 1] if "--state-dir" in argv and argv.index("--state-dir") + 1 < len(argv) else None
        sink = argv[argv.index("--alarm-sink-dir") + 1] if "--alarm-sink-dir" in argv and argv.index("--alarm-sink-dir") + 1 < len(argv) else None
        if state_dir is None:
            return 1
        return service_main(state_dir, sink or os.path.join(state_dir, "alarms"))
    if not argv or argv[0] == "mcp":
        return mcp_main()
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())

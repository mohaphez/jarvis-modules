#!/usr/bin/python3 -I
"""Text Stats: second consumer of the versioned Jarvis local-actions contract."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum, auto
from typing import Any

type RequestId = int | str
type Json = dict[str, Any]

CONTRACT = "jarvis.local-actions/1"
MODULE_ID = "text-stats"
MODULE_VERSION = "0.2.0"
MAX_TEXT_CHARS = 300
MAX_FRAME_BYTES = 64 * 1024
MAX_IDEMPOTENCY = 512
MAX_REQUESTS = 1024
MAX_SAFE_INTEGER = 9_007_199_254_740_991
WORD = re.compile(r"[^\s]+", re.UNICODE)
KEY = re.compile(r"[\x21-\x7e]{1,128}")

CONTRACT_PROPERTY = {"type": "string", "enum": [CONTRACT]}
ACTION_SCHEMAS: dict[str, Json] = {
    "text_stats.describe": {
        "type": "object",
        "properties": {"contract": CONTRACT_PROPERTY},
        "required": ["contract"],
        "additionalProperties": False,
    },
    "text_stats.analyze": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT_CHARS},
            "idempotencyKey": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "required": ["contract", "text", "idempotencyKey"],
        "additionalProperties": False,
    },
    "text_stats.status": {
        "type": "object",
        "properties": {
            "contract": CONTRACT_PROPERTY,
            "idempotencyKey": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "required": ["contract", "idempotencyKey"],
        "additionalProperties": False,
    },
}
SUMMARIES = {
    "text_stats.describe": "Describe the Text Stats local-actions contract and actions.",
    "text_stats.analyze": "Count words and characters once for one idempotency key and return a bounded receipt.",
    "text_stats.status": "Read the saved result for one idempotency key for reconciliation.",
}


class Phase(Enum):
    NEW = auto()
    INITIALIZING = auto()
    READY = auto()


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def reject_constant(_value: str) -> Any:
    raise ValueError("non-finite number")


def valid_id(value: object) -> bool:
    return (
        type(value) is int and 0 <= value <= MAX_SAFE_INTEGER
        or isinstance(value, str) and len(value) <= 128 and all(character.isprintable() for character in value)
    )


def valid_key(value: object) -> bool:
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def valid_text(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_TEXT_CHARS
        and all(character.isprintable() or character in " \t" for character in value)
    )


def receipt(action: str, *, accepted: bool, state: str, code: str | None = None, **fields: Any) -> Json:
    result: Json = {"contract": CONTRACT, "module": MODULE_ID, "moduleVersion": MODULE_VERSION, "action": action, "accepted": accepted, "state": state}
    if code is not None:
        result["code"] = code
    for key, value in fields.items():
        if value is not None:
            result[key] = value
    return result


def args_hash(action: str, arguments: Json) -> str:
    clean = {key: value for key, value in arguments.items() if key != "contract"}
    return hashlib.sha256(json.dumps([action, clean], sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class StatsStore:
    def __init__(self) -> None:
        self.db: sqlite3.Connection | None = None
        self.memory: dict[str, tuple[str, str, str]] = {}
        try:
            path = os.path.join(os.getcwd(), ".jarvis-text-stats.sqlite3")
            db = sqlite3.connect(path, timeout=5.0)
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA secure_delete = ON")
            db.execute("PRAGMA synchronous = FULL")
            db.executescript(
                "CREATE TABLE IF NOT EXISTS idempotency (key TEXT PRIMARY KEY, action TEXT NOT NULL, hash TEXT NOT NULL, response TEXT NOT NULL, created INTEGER NOT NULL) STRICT;"
            )
            db.commit()
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            self.db = db
        except (OSError, sqlite3.Error):
            self.db = None

    def close(self) -> None:
        if self.db is not None:
            self.db.close()

    def get(self, key: str) -> tuple[str, str, str] | None:
        if self.db is not None:
            row = self.db.execute("SELECT action, hash, response FROM idempotency WHERE key = ?", (key,)).fetchone()
            return None if row is None else (str(row[0]), str(row[1]), str(row[2]))
        return self.memory.get(key)

    def put(self, key: str, action: str, digest: str, response: Json) -> None:
        text = json.dumps(response, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if self.db is not None:
            self.db.execute("INSERT OR REPLACE INTO idempotency(key, action, hash, response, created) VALUES (?,?,?,?,?)", (key, action, digest, text, len(self.memory)))
            count = int(self.db.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0])
            if count > MAX_IDEMPOTENCY:
                self.db.execute("DELETE FROM idempotency WHERE key IN (SELECT key FROM idempotency ORDER BY created, key LIMIT ?)", (count - MAX_IDEMPOTENCY,))
            self.db.commit()
        else:
            self.memory[key] = (action, digest, text)
            if len(self.memory) > MAX_IDEMPOTENCY:
                for old in list(self.memory)[: len(self.memory) - MAX_IDEMPOTENCY]:
                    self.memory.pop(old, None)


@dataclass(frozen=True)
class Analysis:
    request_id: RequestId
    key: str
    text: str
    receipt: Json
    event: Json | None


class TextStatsServer:
    def __init__(self) -> None:
        self.phase = Phase.NEW
        self.seen: set[RequestId] = set()
        self.store = StatsStore()

    def send(self, message: Json) -> None:
        frame = json.dumps(message, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if os.write(1, frame) != len(frame):
            raise OSError("output backpressure")

    def result(self, request_id: RequestId, value: Json) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "result": value})

    def error(self, request_id: RequestId | None, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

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
            or "id" in message and not valid_id(message["id"])
        ):
            self.error(None, -32600, "Invalid request")
            return
        method = str(message["method"])
        params = message.get("params", {})
        if "id" not in message:
            if method == "notifications/initialized" and params == {} and self.phase is Phase.INITIALIZING:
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
        elif self.phase is not Phase.READY:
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
        if self.phase is not Phase.NEW:
            self.error(request_id, -32600, "Already initialized")
            return
        if (
            not isinstance(params, dict)
            or set(params) != {"protocolVersion", "capabilities", "clientInfo"}
            or params["protocolVersion"] not in ("2025-11-25", "2025-06-18", "2025-03-26")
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
            self.result(request_id, self.tool_result(receipt("unknown", accepted=False, state="refused", code="invalid_request")))
            return
        name = str(params["name"])
        arguments = params["arguments"]
        if name not in ACTION_SCHEMAS:
            self.result(request_id, self.tool_result(receipt(name[:64], accepted=False, state="refused", code="unknown_action")))
            return
        if not self.validate_schema(name, arguments):
            self.result(request_id, self.tool_result(receipt(name, accepted=False, state="refused", code="invalid_request")))
            return
        if name == "text_stats.describe":
            response = receipt(name, accepted=True, state="succeeded", availableActions=[
                {"name": action, "summary": SUMMARIES[action], "kind": "query" if action != "text_stats.analyze" else "command"}
                for action in SUMMARIES
            ])
        elif name == "text_stats.analyze":
            response, event = self.analyze(request_id, arguments)
        else:
            response, event = self.status(arguments)
        self.result(request_id, self.tool_result(response))
        if event is not None and self.phase is Phase.READY:
            self.send({"jsonrpc": "2.0", "method": "notifications/jarvis.local-actions/1.event", "params": event})

    @staticmethod
    def validate_schema(name: str, arguments: Json) -> bool:
        schema = ACTION_SCHEMAS[name]
        properties = schema["properties"]
        if set(arguments) - set(properties) or any(key not in arguments for key in schema["required"]):
            return False
        for key, value in arguments.items():
            spec = properties[key]
            if spec["type"] == "string":
                if not isinstance(value, str):
                    return False
                if "enum" in spec and value not in spec["enum"]:
                    return False
                if len(value) < spec.get("minLength", 0) or len(value) > spec.get("maxLength", 10**9):
                    return False
            elif spec["type"] == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
                return False
        return True

    def analyze(self, request_id: RequestId, arguments: Json) -> tuple[Json, Json | None]:
        action = "text_stats.analyze"
        if arguments.get("contract") != CONTRACT:
            return receipt(action, accepted=False, state="refused", code="unsupported_contract"), None
        text = arguments.get("text")
        key = arguments.get("idempotencyKey")
        if not valid_text(text) or not valid_key(key):
            return receipt(action, accepted=False, state="refused", code="invalid_request", idempotencyKey=key if valid_key(key) else None), None
        digest = args_hash(action, {"text": text, "idempotencyKey": key})
        existing = self.store.get(str(key))
        if existing is not None:
            stored_action, stored_hash, stored_response = existing
            if stored_action == action and stored_hash == digest:
                return json.loads(stored_response), None
            return receipt(action, accepted=False, state="refused", code="idempotency_conflict", idempotencyKey=str(key)), None
        words = len(WORD.findall(str(text)))
        characters = len(str(text))
        event_id = "ev-" + uuid.uuid4().hex
        response = receipt(action, accepted=True, state="succeeded", idempotencyKey=str(key), requestId=event_id, result={"words": words, "characters": characters})
        self.store.put(str(key), action, digest, response)
        event: Json = {
            "contract": CONTRACT,
            "eventId": event_id,
            "action": action,
            "state": "succeeded",
            "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "idempotencyKey": str(key),
            "result": {"words": words, "characters": characters},
        }
        return response, event

    def status(self, arguments: Json) -> tuple[Json, Json | None]:
        action = "text_stats.status"
        if arguments.get("contract") != CONTRACT:
            return receipt(action, accepted=False, state="refused", code="unsupported_contract"), None
        key = arguments.get("idempotencyKey")
        if not valid_key(key):
            return receipt(action, accepted=False, state="refused", code="invalid_request"), None
        existing = self.store.get(str(key))
        if existing is None or existing[0] != "text_stats.analyze":
            return receipt(action, accepted=False, state="refused", code="not_found", idempotencyKey=str(key)), None
        stored = json.loads(existing[2])
        return receipt(action, accepted=True, state="succeeded", idempotencyKey=str(key), found=True, result=stored.get("result")), None

    @staticmethod
    def tool_result(response: Json) -> Json:
        accepted = response.get("accepted") is True
        return {
            "content": [{"type": "text", "text": "Text Stats completed." if accepted else f"Text Stats refused: {response.get('code', 'refused')}."}],
            "structuredContent": response,
            "isError": not accepted,
        }

    def run(self) -> None:
        pending = bytearray()
        while True:
            line = sys.stdin.buffer.readline(MAX_FRAME_BYTES + 1)
            if not line:
                return
            if len(line) > MAX_FRAME_BYTES or not line.endswith(b"\n"):
                raise OSError("frame too large")
            self.receive(line.removesuffix(b"\n").removesuffix(b"\r"))


def main() -> int:
    os.umask(0o077)
    server: TextStatsServer | None = None
    try:
        server = TextStatsServer()
        server.run()
    except OSError:
        return 1
    finally:
        if server is not None:
            server.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/python3 -I
"""One bounded, cancellable countdown over Jarvis's newline JSON-RPC subset."""

import json
import math
import os
import re
import select
import time
from dataclasses import dataclass
from enum import Enum, auto

type RequestId = int | str

MAX_SECONDS = 86_400
SECONDS = re.compile(r"[1-9][0-9]{0,4}")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_FRAME_BYTES = 256 * 1024
MAX_REQUESTS = 4096
MAX_SAFE_INTEGER = 9_007_199_254_740_991
INPUT_SCHEMA = {
    "type": "object",
    "properties": {"seconds": {"type": "string", "minLength": 1, "maxLength": 5}},
    "required": ["seconds"],
    "additionalProperties": False,
}


class Phase(Enum):
    NEW = auto()
    INITIALIZING = auto()
    READY = auto()


@dataclass(frozen=True)
class Countdown:
    request_id: RequestId
    seconds: str
    deadline: float


def valid_id(value: object) -> bool:
    return (
        type(value) is int and 0 <= value <= MAX_SAFE_INTEGER
        or isinstance(value, str) and len(value) <= 128
        and all(character.isprintable() for character in value)
    )


def valid_token(value: object) -> bool:
    if isinstance(value, str):
        return len(value) <= 128 and all(character.isprintable() for character in value)
    return type(value) in (int, float) and abs(value) <= MAX_SAFE_INTEGER and math.isfinite(value)


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def reject_constant(_value: str) -> object:
    raise ValueError("non-finite number")


def send(message: dict[str, object]) -> None:
    frame = json.dumps(message, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if os.write(1, frame) != len(frame):
        raise OSError("output backpressure")


def result(request_id: RequestId, value: dict[str, object]) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": value})


def error(request_id: RequestId | None, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def refused(request_id: RequestId, code: str) -> None:
    result(request_id, {
        "content": [{"type": "text", "text": f"Timer refused: {code}."}],
        "structuredContent": {"status": code},
        "isError": True,
    })


class TimerServer:
    def __init__(self) -> None:
        self.phase = Phase.NEW
        self.active: Countdown | None = None
        self.seen: set[RequestId] = set()

    def receive(self, line: bytes) -> None:
        try:
            message: object = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
        except (UnicodeError, ValueError, RecursionError):
            error(None, -32700, "Parse error")
            return
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
            or len(message["method"]) > 128
            or set(message) - {"jsonrpc", "id", "method", "params"}
            or "id" in message and not valid_id(message["id"])
        ):
            error(None, -32600, "Invalid request")
            return
        method = message["method"]
        params = message.get("params", {})
        if "id" not in message:
            self.notify(method, params)
            return
        request_id: RequestId = message["id"]
        if request_id in self.seen:
            return
        if len(self.seen) >= MAX_REQUESTS:
            raise OSError("request budget exhausted")
        self.seen.add(request_id)
        if method == "ping":
            if params != {}:
                error(request_id, -32602, "Invalid params")
            else:
                result(request_id, {})
        elif method == "initialize":
            self.initialize(request_id, params)
        elif self.phase is not Phase.READY:
            error(request_id, -32600, "Not initialized")
        elif method == "tools/list":
            if params != {}:
                error(request_id, -32602, "Invalid params")
            else:
                result(request_id, {"tools": [{"name": "start_timer", "inputSchema": INPUT_SCHEMA}]})
        elif method == "tools/call":
            self.start(request_id, params)
        else:
            error(request_id, -32601, "Method not found")

    def initialize(self, request_id: RequestId, params: object) -> None:
        if self.phase is not Phase.NEW:
            error(request_id, -32600, "Already initialized")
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
            error(request_id, -32602, "Invalid params")
            return
        self.phase = Phase.INITIALIZING
        result(request_id, {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "timer", "version": "0.2.0"},
        })

    def notify(self, method: str, params: object) -> None:
        if method == "notifications/initialized" and params == {} and self.phase is Phase.INITIALIZING:
            self.phase = Phase.READY
        elif method == "notifications/cancelled" and isinstance(params, dict):
            request_id = params.get("requestId")
            if (
                not set(params) - {"requestId", "reason"}
                and valid_id(request_id)
                and ("reason" not in params or isinstance(params["reason"], str))
                and self.active is not None
                and type(request_id) is type(self.active.request_id)
                and request_id == self.active.request_id
            ):
                active = self.active
                self.active = None
                refused(active.request_id, "cancelled")

    def start(self, request_id: RequestId, params: object) -> None:
        if (
            not isinstance(params, dict)
            or set(params) - {"name", "arguments", "_meta"}
            or params.get("name") != "start_timer"
            or not isinstance(params.get("arguments"), dict)
            or set(params["arguments"]) != {"seconds"}
        ):
            refused(request_id, "invalid_request")
            return
        seconds = params["arguments"]["seconds"]
        meta = params.get("_meta", {})
        if (
            not isinstance(seconds, str) or SECONDS.fullmatch(seconds) is None or int(seconds) > MAX_SECONDS
            or not isinstance(meta, dict) or set(meta) - {"progressToken"}
            or "progressToken" in meta and not valid_token(meta["progressToken"])
        ):
            refused(request_id, "invalid_request")
            return
        if self.active is not None:
            refused(request_id, "busy")
            return
        self.active = Countdown(request_id, seconds, time.monotonic() + int(seconds))
        if "progressToken" in meta:
            send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                "progressToken": meta["progressToken"], "progress": 0, "total": int(seconds),
            }})

    def expire(self) -> None:
        active = self.active
        if active is not None and time.monotonic() >= active.deadline:
            self.active = None
            result(active.request_id, {
                "content": [{"type": "text", "text": "Timer finished."}],
                "structuredContent": {"status": "elapsed", "seconds": active.seconds},
                "isError": False,
            })

    def run(self) -> None:
        pending = bytearray()
        os.set_blocking(1, False)
        while True:
            delay = None if self.active is None else max(0, self.active.deadline - time.monotonic())
            readable, _, _ = select.select([0], [], [], delay)
            if readable:
                chunk = os.read(0, 4096)
                if not chunk:
                    return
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
            self.expire()


def main() -> int:
    try:
        TimerServer().run()
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

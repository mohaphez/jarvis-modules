#!/usr/bin/python3 -I
"""Count words and characters locally over Jarvis's newline JSON-RPC subset."""

import json
import os
import re
import sys
from dataclasses import dataclass
from enum import Enum, auto

type RequestId = int | str

MAX_TEXT_CHARS = 300
MAX_FRAME_BYTES = 64 * 1024
MAX_REQUESTS = 1024
MAX_SAFE_INTEGER = 9_007_199_254_740_991
INPUT_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT_CHARS}},
    "required": ["text"],
    "additionalProperties": False,
}
WORD = re.compile(r"[^\s]+", re.UNICODE)


class Phase(Enum):
    NEW = auto()
    INITIALIZING = auto()
    READY = auto()


@dataclass(frozen=True)
class Analysis:
    request_id: RequestId
    text: str


def valid_id(value: object) -> bool:
    return (
        type(value) is int and 0 <= value <= MAX_SAFE_INTEGER
        or isinstance(value, str) and len(value) <= 128
        and all(character.isprintable() for character in value)
    )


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
        "content": [{"type": "text", "text": f"Text Stats refused: {code}."}],
        "structuredContent": {"status": code},
        "isError": True,
    })


class TextStatsServer:
    def __init__(self) -> None:
        self.phase = Phase.NEW
        self.pending: Analysis | None = None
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
                result(request_id, {"tools": [{"name": "analyze_text", "inputSchema": INPUT_SCHEMA}]})
        elif method == "tools/call":
            self.analyze(request_id, params)
        else:
            error(request_id, -32601, "Method not found")

    def initialize(self, request_id: RequestId, params: object) -> None:
        if self.phase is not Phase.NEW:
            error(request_id, -32600, "Already initialized")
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
            error(request_id, -32602, "Invalid params")
            return
        self.phase = Phase.INITIALIZING
        result(request_id, {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "text-stats", "version": "0.1.0"},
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
                and self.pending is not None
                and type(request_id) is type(self.pending.request_id)
                and request_id == self.pending.request_id
            ):
                pending = self.pending
                self.pending = None
                refused(pending.request_id, "cancelled")

    def analyze(self, request_id: RequestId, params: object) -> None:
        if (
            not isinstance(params, dict)
            or set(params) - {"name", "arguments", "_meta"}
            or params.get("name") != "analyze_text"
            or not isinstance(params.get("arguments"), dict)
            or set(params["arguments"]) != {"text"}
        ):
            refused(request_id, "invalid_request")
            return
        text = params["arguments"]["text"]
        meta = params.get("_meta", {})
        if (
            not isinstance(text, str)
            or not (1 <= len(text) <= MAX_TEXT_CHARS)
            or any(not (character.isprintable() or character in " \t") for character in text)
            or not isinstance(meta, dict)
            or set(meta) - {"progressToken"}
            or "progressToken" in meta and not (type(meta["progressToken"]) in (int, float) and abs(meta["progressToken"]) <= MAX_SAFE_INTEGER)
        ):
            refused(request_id, "invalid_request")
            return
        if self.pending is not None:
            refused(request_id, "busy")
            return
        self.pending = Analysis(request_id, text)

    def complete(self) -> None:
        pending = self.pending
        if pending is None:
            return
        self.pending = None
        words = len(WORD.findall(pending.text))
        characters = len(pending.text)
        result(pending.request_id, {
            "content": [{"type": "text", "text": "Text analyzed."}],
            "structuredContent": {"words": words, "characters": characters},
            "isError": False,
        })

    def run(self) -> None:
        pending = bytearray()
        while True:
            line = sys.stdin.buffer.readline(MAX_FRAME_BYTES + 1)
            if not line:
                return
            if len(line) > MAX_FRAME_BYTES or not line.endswith(b"\n"):
                raise OSError("frame too large")
            self.receive(line.removesuffix(b"\n").removesuffix(b"\r"))
            self.complete()


def main() -> int:
    try:
        TextStatsServer().run()
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

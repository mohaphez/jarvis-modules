# Timer

Timer 0.2.0 is an optional external module for Jarvis engine 0.1.x with support
for explicitly bounded independent jobs. It waits locally for an approved
countdown of up to 24 hours and returns an expiry receipt. It does not play
sound, send a desktop notification, read a transcript, access files or use the
network. The host owns approval, job retention and any later alert.

## Contract

[jarvis.module.json](jarvis.module.json) declares module `timer`, server `timer`
and the single tool `start_timer`. [timer.py](timer.py) is its executable stdio
server. It requires Linux and `/usr/bin/python3` version 3.12 or later, with only
the standard library. Keep its executable bit. Its isolated interpreter ignores
Python environment variables and user packages. No dependencies or settings are
required. The manifest requests only capability `timer` of kind `local`.
Installing or discovering it grants no permission to call it.

The exact arguments for a 30-second countdown are:

```json
{"seconds":"30"}
```

`seconds` is a required ASCII decimal **string**, from `"1"` through `"86400"`.
There are no other arguments. Numbers, leading zeros, signs, whitespace,
fractions, non-ASCII digits and extra fields are refused without starting a
countdown. Discovery describes a one-to-five-character string; `timer.py`
validates its ASCII digits and numeric ceiling before creating a countdown.
The string shape also fits the independent-job input contract. The manifest
allows one concurrent call, an 86,460-second ceiling and a 1,024-byte result.
The trusted host must explicitly request and approve a deadline based on the
exact duration plus bounded setup and delivery time. A lower host limit still
applies; the manifest does not extend ordinary session work or approval time.

## Protocol and lifecycle

Messages are UTF-8 JSON-RPC 2.0, one object per newline. The server accepts
`initialize`, `notifications/initialized`, `tools/list`, `tools/call`,
`notifications/cancelled` and `ping`. It supports protocol versions `2025-11-25`,
`2025-06-18` and `2025-03-26`. Initialization must finish before discovery or
calls. The tool schema is strict and has no cursor or additional properties.

For example, send initialization, wait for its response, then send the
initialized notification and discovery request in order:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"example-client","version":"0.1.0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
```

After discovery, start the countdown:

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"start_timer","arguments":{"seconds":"30"}}}
```

Only after at least 30 seconds of monotonic elapsed time does request 3 return:

```json
{"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"Timer finished."}],"structuredContent":{"status":"elapsed","seconds":"30"},"isError":false}}
```

There is no early success or alarm after the call returns. An optional
`params._meta.progressToken` requests exactly one `notifications/progress` at
confirmed start, with that token, `progress: 0` and numeric `total: 30`.
Without a token the server sends no progress. A progress event acknowledges
start and does not prove expiry.

While a countdown is active, another distinct call returns `isError: true`
with status `busy`, leaving the first deadline unchanged. A cancellation such as
the following clears request 3 and answers it promptly with `isError: true`
and status `cancelled`. It will never subsequently return `elapsed`.

```json
{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":3}}
```

A wrong cancellation ID has no effect. Every request ID is remembered until
process exit. Duplicate and replayed IDs are silently dropped, including a
duplicate of the active call, so they cannot create a second timer or a second
response with the same ID. IDs are nonnegative safe integers or printable
strings up to 128 characters. After 4,096 distinct requests the process closes
instead of evicting replay protection. A fresh process has no previous ledger
and never resumes a countdown. The host must not retry an uncertain call.

Input frames are limited to 256 KiB excluding the newline. Oversized frames
close the process. Malformed JSON, duplicate object keys and non-finite numbers
are rejected. Output backpressure closes the process instead of blocking
cancellation. EOF exits promptly, including mid-countdown; a partial final
frame is discarded. The host also enforces its sandbox lifetime, session end
and forced termination. No countdown or request data is saved to disk or logged.

A job's terminal status describes its exchange with the host. A successful
exchange can still contain `isError: true`. Treat only `isError: false` with
`structuredContent.status: "elapsed"` and the matching `seconds` as an expiry
receipt. All module output remains untrusted data and cannot authorize a UI
action or another tool.

## Verification and next gate

Historical verification for Timer 0.1.0 on 17 December 2026 used engine SDK revision
`dab8ca562dc0e3731323a4ead8db6b2a5bbb65e5`, on Linux with Python 3.14.10 and
Node 22.22.3. Synthetic verification through the actual `ModuleLauncher`
sandbox and existing MCP client passed. A real 30-second call returned one
expiry receipt after 30.029 seconds, with no result at one second and no
unsolicited progress. Cancellation returned in under two milliseconds, kept
the connection usable and produced no later expiry. Overlap, wrong IDs,
replay, malformed arguments, framing limits, EOF and forced termination also
passed. Every launched sandbox exited. Python 3.12 and 3.13 compatibility
has not been verified by running those interpreters.

To repeat the synthetic journey, validate the manifest with the SDK, launch
the module through `ModuleLauncher`, and connect the existing MCP client.
Verify discovery, a real 30-second call without early success,
correlated progress, overlap, replay, cancellation, EOF and forced shutdown in
an isolated synthetic session. The expected cancellation response arrives
before the client's one-second cancellation grace and produces no later expiry.
Validate malformed arguments without a countdown, then close the sandbox and
check that no process remains.

Installed CLI, catalog installation, permissions UI, spoken requests and
physical alerts require separate integration checks. They are not delivered by
these files. The next acceptance journey installs this external module, approves
the exact Timer action, ends voice while the app stays open, and checks that
the host delivers one alert at expiry on consented hardware.

Version 0.2.0 changes the argument schema and therefore requires a new artifact
pin and discovery fingerprint. A short elapsed receipt verifies the process
path; a 24-hour wall-clock countdown remains unverified.

Extend the accepted duration in `MAX_SECONDS` only after reviewing the manifest
timeout and the host's deadline policy. Recheck discovery fingerprints and
independent-job callers whenever the schema or result contract changes.

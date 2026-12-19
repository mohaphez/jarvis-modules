# Timer 0.3.0

Timer is an independent local countdown module and the first implementation of the
versioned `jarvis.local-actions/1` contract. Its own SQLite store is authoritative for
timers, stable ids, titles, alarms, events and idempotency. The standalone service uses Python, private local storage and Linux `pw-cat` for audible alarms.
It works without Jarvis, an account or a network connection.

## Standalone use

`timer.py` is also a small command-line client and detached local service. State lives in
`--state-dir DIR` (default `$XDG_STATE_HOME/jarvis-timer` or `$HOME/.local/state/jarvis-timer`);
the first command safely starts one owner-only background service:

```sh
timer.py start 5m --title Tea --sound chime --idempotency-key tea-1
timer.py start 90s --title Eggs --sound bell --idempotency-key eggs-1
timer.py list
timer.py status "$TIMER_ID"
timer.py cancel "$TIMER_ID"
timer.py completed
timer.py events
timer.py stop
```

`--sound chime|bell|off` selects one generated fixed bounded tone pattern per timer; `off`
is silent (`--alarm off` remains an equivalent silent choice). On Linux the standalone
service plays the selected sound through the fixed `/usr/bin/pw-cat` (or `pw-cat` found on
the owner PATH) playback invocation with fixed arguments and no shell, bounded to under one
second and a short child timeout. A missing/failed player records one `timer.alarm_failed`
event and a delivery file with `delivered: false` when the sink is writable without retrying; a duplicate/restarted
service never rings a claimed or delivered completion twice. Tests use a private fake
`pw-cat` that records bounded PCM bytes/hash/peak; no owner audio or device is touched.

Every command accepts `--json` and `--state-dir DIR`. Durations are `1s` through `24h`,
plain seconds, or combinations such as `1h30m`. Names are optional printable Unicode titles
up to 80 code points/320 UTF-8 bytes (controls/format characters refused); duplicate titles
are separate timers with distinct ids. Starting returns an immediate accepted receipt and
exits; the detached service keeps running without a terminal, Jarvis or voice. Another
invocation sees the same state. `list --active`, `list --completed`, and `completed [id]`
inspect stored records. MCP list/events pages are bounded to 8 records and a 6,000-byte
wire-result budget (measured on both escaped-ASCII and UTF-8 JSON) with `nextCursor`/
`nextAfter` so all active timers remain reachable even behind completed history; the CLI
walks pages internally. Remaining time uses a
monotonic clock while the service runs and a persisted wall-clock deadline for recovery.
At most 32 pending timers and 256 stored timers are kept; events and idempotency receipts
are bounded (512 each).

Start and cancel are idempotent by `--idempotency-key`: repeating the same key and
arguments returns the original receipt without a second effect; reusing a key for
different arguments is refused. Missing ids are refused, cancelling an elapsed timer is
refused, and cancelling an already cancelled timer is an accepted no-op.

### Alarms and recovery

With `--alarm on` (the default), completion writes exactly one atomic delivery file
`alarm-<eventId>.json` into `--alarm-sink-dir DIR` (default `<state-dir>/alarms`) using
`O_EXCL`; a duplicate or restarted service cannot ring twice. With `--alarm off`, no
delivery file is written. `timer events` shows bounded progress and terminal events. If
the service is stopped or killed while a timer is pending, alarms do not fire while it is
stopped: the next start recovers the persisted deadline, marks overdue timers elapsed
and attempts any pending alarm delivery once. A failed sink records a failure event without a second attempt.
Timer retires its default alarm receipts with the oldest completed records as the 256-timer
limit is reached. Files exported to an explicit external sink are managed by its owner. No system service or
autostart is installed.

The service uses an owner-only state directory (0700), an owner-only Unix socket (0600),
and a single-owner `flock` acquired before SQLite state open/recovery; a second service
exits without touching the owner's socket or pid. The lock file is retained (never
unlinked while live or after stop). Requests are bounded JSON frames with an exact protocol
version, action and argument object; malformed or version-mismatched requests are refused.
`stop` acknowledges, waits boundedly for the service to release its lock and remove its
own socket/pid, and never unlinks a live lock/socket/pid on timeout. Stale sockets and pid
files from a dead owner are removed only while holding the exclusive lock.

## MCP and the shared contract

With no positional CLI command, `timer.py` runs an isolated stdio MCP server
(`python3 -I`) whose working directory is its private state directory. Initialization
advertises experimental capability `jarvis.local-actions/1`; every tool schema requires
`"contract": "jarvis.local-actions/1"`. The declared actions are:

- `timer.describe` — action catalogue and summaries.
- `timer.start` — `seconds`, optional printable Unicode `title`, `alarm: "on"|"off"`,
  optional `sound: "chime"|"bell"|"off"`, required `idempotencyKey`; returns an immediate
  accepted/receipt with stable timer id. `sound: "off"`/`alarm: "off"` is silent.
- `timer.list` — optional `includeCompleted`, `limit` (1–8) and `cursor` (exclusive
  `created_order` upper bound), returning `timers` and optional `nextCursor` within budget.
  With `includeCompleted: false`, only pending timers are queried so active timers behind
  completed history remain directly reachable.
- `timer.status` — one timer by stable `timerId`.
- `timer.cancel` — idempotent cancel by `timerId` and `idempotencyKey`.
- `timer.events` — bounded durable events after `after` sequence cursor, optional `limit`
  (1–8), `includeAcked`; returns `events` and `nextAfter` within budget for reconciliation.
- `timer.ack` — acknowledge up to 32 event ids, marking matching alarm reminders delivered.

Receipts and events carry the contract, module id/version, action, state and correlation
ids. `tools/call` returns `isError: false` only for accepted receipts; refusals use
`isError: true` with a safe `code`. Accepted starts, cancellations and completions emit
`notifications/jarvis.local-actions/1.event`; the terminal completion event is also
persisted for reconciliation across disconnect. The MCP server never writes alarm files
itself: the trusted host owns one local cue and acknowledgement for each event, and
must deduplicate by event id and reconcile with `timer.status`/`timer.events` after a
lost response or reconnect. Request ids are remembered for replay protection, duplicate
frames are dropped, and malformed frames or messages end or refuse safely.

## Verification scope

`timer.py` compiles and runs on the isolated Linux Python used here (3.12 or later
standard library). Direct module journeys cover concurrent named timers, distinct alarms,
immediate acknowledgement, cross-process state, monotonic remaining time, duplicate
titles, invalid and over-limit durations, wrong-version/malformed local clients, alarm
sink exclusivity, idempotent retries and conflicts, cancellation, stop/restart and
kill recovery, event replay/acknowledgement and protocol rejection. Sandbox journeys
through the engine's bwrap `ModuleLauncher` and shared `LocalActionsSession` cover
discovery, full action schemas, immediate receipts, duplicate/lost/reconnect
reconciliation, typed refusal of unknown versions and Text Stats as a second consumer.
Physical audio, desktop notifications, real 24-hour wall-clock expiry and escalation to
a system service remain unverified and uninstalled by design.

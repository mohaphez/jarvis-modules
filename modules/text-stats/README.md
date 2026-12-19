# Text Stats 0.2.0

Text Stats counts words and characters in one bounded piece of text. It is the second
consumer of the shared `jarvis.local-actions/1` contract and requests only the
`text-stats` capability of kind `local`. It needs no account, network, device, file
permission or background service; its private working directory may hold a bounded
SQLite idempotency store.

## Actions

The MCP server (`python3 -I text_stats.py`) advertises experimental capability
`jarvis.local-actions/1`, and every action schema requires that exact `contract` value:

- `text_stats.describe` — action catalogue.
- `text_stats.analyze` — `{ "contract": "jarvis.local-actions/1", "text": string,
  "idempotencyKey": string }`; counts 1–300 printable characters and returns an immediate
  receipt with `requestId` and `{ "words", "characters" }`. The module never echoes the
  supplied text.
- `text_stats.status` — `{ "contract", "idempotencyKey" }`; reads the saved result for
  reconciliation.

Receipts and terminal events follow the same bounded request/receipt/event path as Timer.
Repeating an idempotency key with identical arguments returns the stored receipt and
never counts or notifies twice; reusing a key with different arguments is refused with
`idempotency_conflict`, and a missing key is refused with `not_found`. Unknown contract
versions, malformed input, oversized text and extra fields are refused without an
effect. A successful analysis emits one `notifications/jarvis.local-actions/1.event`
terminal event; the host deduplicates by `eventId`. Idempotency state is bounded to 512
keys and persists in the private work directory across process restarts if available,
with a bounded in-memory fallback.

Install and enable the pinned artifact, approve its local `text-stats` capability, then
use a host that recognizes the reviewed Text Stats adapter (typed `wordcount <text>` or
the curated English phrase “Count the words in …”). Installation grants no authority;
the host checks current review, capability approval, desktop policy and run mode for each
request. Changing bytes requires a new module version, digest and explicit upgrade with
reapproval. The module source is validated with the engine module validator and packed
with the SDK.

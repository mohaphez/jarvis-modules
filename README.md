# jarvis-modules
Optional skills and MCP tools for Jarvis. This repository contains module sources, not a published release. Installing a module leaves it disabled.

## Modules

| Module | What it does | Requirements |
| --- | --- | --- |
| [Timer 0.3.0](modules/timer/README.md) | Standalone named concurrent local timers with an owner-only local service, fixed audible chime/bell or silent choice via bounded Linux playback, alarm receipts, recovery and the shared local-actions MCP contract. | Linux, Python 3.12 or later, and `pw-cat` for standalone sound. Jarvis is optional. |
| [English Coach](modules/english-coach/README.md) | Offers English practice on request. Explanations can use another language if the selected model supports it. | Jarvis 0.1.x and a host that can select the skill |
| [Text Stats 0.2.0](modules/text-stats/README.md) | Counts words and characters locally in 1–300 supplied characters using the shared request, receipt and event contract. | Jarvis Linux beta with the reviewed Text Stats adapter and Python 3.12 or later |

Enabling English Coach makes its instructions available to the host. It does not start a lesson or grant permission to share data. Live tutoring and voice have not been verified.

Timer 0.3.0 and Text Stats 0.2.0 share the versioned `jarvis.local-actions/1` contract: capability/action discovery, typed requests carrying correlation and idempotency ids, immediate accepted/refused receipts, query/list/cancel/status actions, and bounded progress/terminal events reconciled after disconnect. A module owns its state and outcomes; the host owns review, capability approval, permissions, local cues and lifecycle. Timer also runs standalone with its own SQLite store and detached owner-only service; Jarvis-created timers use a separate private work directory and never affect standalone timers. Install and enable a module deliberately, approve its local capability, and use the reviewed host paths; changing bytes requires a new exact pin and explicit reapproval, preserving the prior artifact for rollback. When staged starter artifacts are present, guided setup offers Timer, English Coach and optionally Text Stats with exact digest/capability disclosure; Text Stats is never approved automatically. Physical audio, physical desktop notifications, real 24-hour expiry, live providers/accounts and full installed hardware remain unverified.

## Build a module

Start with the [skill module template](templates/skill/README.md) to validate, pack and install a skill in a disposable store.

## Engine integration

A skill module supplies guidance for one explicitly selected session. A local-actions module declares a `local` capability, a stdio server and fixed contract tools; its schemas must require `"contract": "jarvis.local-actions/1"`, and the host validates discovery, the capability, the complete action set and the aggregate fingerprint before launching it in the Linux sandbox with an optional private work directory. The host sends typed requests and treats each receipt as data: accepted/refused is explicit, unknown outcomes are never blindly replayed, and status/events reconcile after disconnect. Modules may emit only bounded `notifications/jarvis.local-actions/1.event` notifications; the host forwards, validates, deduplicates and acknowledges them. Installation, enable, exact-pin review, capability approval, desktop verification, run authority and provider sharing remain separate decisions. The host capability inventory reports unavailable reasons (`not_installed`, `disabled`, `pin_mismatch`, `capability_not_approved`, missing desktop verification, provider route unavailable, `no_production_route`), and generic reviewed tools are described from curated inventory entries rather than module text. See the engine guide `docs/development/adding-a-tool.md` for the full checklist and validation journeys, including denial, malformed input, cancellation, lost acknowledgement and restart.

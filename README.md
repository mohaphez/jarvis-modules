# jarvis-modules
Optional skills and MCP tools for Jarvis. This repository contains module sources, not a published release. Installing a module leaves it disabled.

## Modules

| Module | What it does | Requirements |
| --- | --- | --- |
| [Timer 0.2.0](modules/timer/README.md) | Runs a local countdown from 1 second to 24 hours and returns an expiry receipt. Jarvis handles alerts. | Jarvis Linux beta with long countdown support and Python 3.12 or later |
| [English Coach](modules/english-coach/README.md) | Offers English practice on request. Explanations can use another language if the selected model supports it. | Jarvis 0.1.x and a host that can select the skill |
| [Text Stats 0.1.0](modules/text-stats/README.md) | Counts words and characters locally in 1–300 supplied characters and returns a bounded receipt. | Jarvis Linux beta with the reviewed Text Stats adapter and Python 3.12 or later |

Enabling English Coach makes its instructions available to the host. It does not start a lesson or grant permission to share data. Live tutoring and voice have not been verified.

Text Stats is a second installed local tool consumer alongside Timer. The engine's reviewed installed adapter registry pins this module version and digest, validates its `analyze_text` receipt shape and word/character counts, and routes bounded requests through the same independent job lifecycle, approval, revocation and history. Install and enable it disabled by default, approve its local `text-stats` capability deliberately, and use `wordcount <text>` or the reviewed English phrase “Count the words in …”. When a staged `text-stats-0.1.0.jmod` is present beside the Timer and English Coach starter artifacts, guided setup in `jarvis run` offers it with exact digest/capability disclosure and one explicit choice to install and enable it; its local capability is never approved automatically and also needs a separate deliberate module-manager approval (an older Timer+Coach-only sidecar directory remains supported and quiet). Voice audio, physical output, real desktop/account integration and live peers remain unverified.

## Build a module

Start with the [skill module template](templates/skill/README.md) to validate, pack and install a skill in a disposable store.

## Engine integration

A skill module supplies guidance for one explicitly selected session; an independent job tool declares a `local` capability, a stdio server and fixed tools, then runs through the engine's one executor and `IndependentJobRunner` with a durable claim, deadline, cancellation, bounded result and one-time notice. Installation, enable, exact-pin review, capability approval, desktop verification, run authority and provider sharing are separate decisions. Keep tool-specific input canonicalization and receipt validation in the adapter; do not add a separate runner, shell command, arbitrary tool output path or model prompt branch per tool. The engine's host capability inventory reports unavailable reasons (`not_installed`, `disabled`, `pin_mismatch`, `capability_not_approved`, missing desktop verification, provider route unavailable, `no_production_route`), and generic reviewed tools are described to the model from curated inventory entries rather than module text. See the engine guide `docs/development/adding-a-tool.md` for the full checklist and validation journeys, including denial, malformed input, cancellation, lost acknowledgement and restart. Changing reviewed bytes requires a distinct new version and digest, explicit upgrade/reapproval and preserved old pins.

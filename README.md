# jarvis-modules
Optional skills and MCP tools for Jarvis. This repository contains module sources, not a published release. Installing a module leaves it disabled.

## Modules

| Module | What it does | Requirements |
| --- | --- | --- |
| [Timer](modules/timer/README.md) | Runs a local countdown for 1–45 seconds and returns an expiry receipt. Jarvis handles alerts. | Jarvis 0.1.x on Linux and Python 3.12 or later |
| [English Coach](modules/english-coach/README.md) | Offers English practice on request. Explanations can use another language if the selected model supports it. | Jarvis 0.1.x and a host that can select the skill |

Enabling English Coach makes its instructions available to the host. It does not start a lesson or grant permission to share data. Live tutoring and voice have not been verified.

## Build a module

Start with the [skill module template](templates/skill/README.md) to validate, pack and install a skill in a disposable store.

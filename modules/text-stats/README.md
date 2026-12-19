# Text Stats 0.1.0

This local MCP module counts words and characters in one bounded piece of text. It requests
only the `text-stats` capability of kind `local`, declares one stdio server and one tool
(`analyze_text`), and needs no account, network, file, device or background process.

- Input: exactly `{ "text": string }`, 1–300 printable characters.
- Result: exactly `{ "words": non-negative integer, "characters": non-negative integer }`.
- Refusals: invalid request, busy or cancelled; the module never echoes the supplied text.

Install and enable the pinned artifact, approve its local capability, then use a host that
recognizes the reviewed Text Stats adapter. Hands-free English speech such as “Count the
words in hello world” and the typed `wordcount <text>` owner command both follow the same
bounded independent-job path. Installation grants no authority; the host checks current
review, capability approval, desktop policy and run mode for each request.

The module source is reviewed with the engine's module validator and packed with the SDK.
Changing its bytes requires a new module version, digest, explicit upgrade and reapproval.

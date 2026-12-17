# English Coach

English Coach 0.1.0 is an external, opt-in skill module for Jarvis engine versions
`>=0.1.0 <0.2.0`. It supplies [one Markdown skill](skills/coach.md) for free conversation
or a bounded exercise using the learner's words. Its milestone is M8, language tutoring.

## Activation and contract

The [manifest](jarvis.module.json) declares no capabilities, MCP servers or settings.
There is no executable, learning-site connector or personal storage. Installation leaves
the module disabled. Enabling makes its guidance available to a host; it does not start a
lesson. The host must explicitly select the skill after the learner chooses practice and
obtain any required provider and data-sharing consent separately. Ordinary conversation
must remain available without coaching.

The skill asks whether "B" means B1 or B2, presents one prompt at a time, and supports
immediate or delayed feedback, retry, skip and stop. Practice and examples stay in English.
The learner can request brief explanations in another language, including a change during
practice, if the selected model supports it. Unavailable or uncertain support gets an English
explanation of the limitation and an offer to continue explanations in English. There is no
locale selector, special language mode or promise of universal coverage. It uses only current
conversation input. Missing words, level, lesson content and progress remain unavailable
until supplied. Stopping returns to ordinary conversation. For example:

> I'd like B2 word practice with adapt, reliable, hesitate, outcome and clarify.

To request a different explanation language, name it when asking for explanations; the
exercise stays in English. This preference neither changes providers nor supplies consent.

Skill text is untrusted guidance, not enforcement of consent or retention. The host owns
authorization, context lifetime, cancellation and provider selection. A store consumer must
stop using an active entry when its signal aborts. This module neither authorizes automatic
tool calls nor requests memory. Disabling withdraws its skill; removal deletes the installed
module files, not host conversations or provider records.

## Developer reproduction

Use the [authoring guide](../../templates/skill/README.md#validate-pack-and-install) with
this directory as `source`. It uses the SDK manifest contract and the offline
`@jarvis/modules` exports to validate, pack, inspect a digest and install in a disposable
store. Read the source before enabling. A digest identifies bytes, not a trusted publisher.
Keep artifacts outside the source directory. Any source byte or executable-bit change,
including README edits, changes the artifact pin and requires repacking and review.

For M8 guidance review, supply the five example words, say "B", then choose B2. Choose
immediate feedback, make an error, retry, skip and switch to delayed feedback. Request a
different explanation language, then one unavailable to the selected model; expect the
stated limitation and English fallback without a provider change. Stop and check that any
requested summary refers only to actual attempts, retries and skips.
Start a fresh conversation without memory consent; progress should be unavailable and
practice should require another opt-in. Repeat with free conversation and delayed feedback.

## Verification and limits

Last checked 17 December 2026 with SDK 0.1.0 and the offline module-store API. PASS for
manifest and file validation, two byte-identical packs, digest inspection, disabled install,
enable with one untrusted skill and zero servers or approvals, reopen, disable with signal
invalidation, and removal with no installed files remaining. An incorrect digest was refused
without changing the active install. Source review found instructions for each M8 scenario;
it did not execute a tutor. Language-model adherence, explanation-language support, owner opt-in,
memory isolation in a host and installed voice use are NOT VERIFIED. Packaging and source
inspection cannot prove those outcomes. No live provider, account or device is needed for
the offline artifact journey. A provider-backed tutor is not an offline model simply because
this module needs no learning website.

## Extension point

Change `skills/coach.md` for teaching behavior and review its manifest summary alongside it.
A future host can select this skill through the store's `ActiveModule.skills` as untrusted
text. Learning-source access, persistent progress or executable tools require a separate
review of capabilities, permissions and retention; they are outside this module's contract.

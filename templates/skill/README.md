# Skill module template

> The engine now separates installed capabilities into a single host inventory and shares
> executor, independent-job and status helpers across tools. Before releasing a new module or
> tool, follow the engine's `docs/development/adding-a-tool.md` checklist (lifetime, typed
> inputs, bounded output, explicit refusals, cancellation, receipts, diagnostics and
> validation). A module cannot grant itself runtime authority or lower verification rules, and
> another reviewed tool should not require a new hard-coded model prompt branch.

This is a working permission-free example, `example.skill` 0.1.0, for Jarvis engine
`>=0.1.0 <0.2.0`. It supplies a [plain-language summary skill](skills/overview.md).
It is the module-authoring feature record, last checked 17 December 2026.

## Copy and rename

Copy this whole directory to a new developer directory outside an installed store. Keep
the source files non-executable with mode 0644. Edit [jarvis.module.json](jarvis.module.json):

1. Replace `example.skill` with a unique lowercase module id such as `example.study-notes`.
   Use letters and digits with single dots or hyphens between segments, starting with a
   letter. Change the name, module summary and version for your module.
2. Keep `manifestVersion` at the SDK-supported value. Choose `engine.minimum` inclusive
   and `engine.below` exclusive based on engine versions you actually verify.
3. Edit the skill id, summary and Markdown. If you rename the file, update `skills[].path`
   to its exact relative path. The current `overview` id is already valid. Keep paths
   portable with forward slashes and without `.` or `..` segments.
4. Keep capabilities, servers and settings empty for conversation guidance. The required
   limits describe tool-call ceilings; they do not create a tool or limit model tokens.

The SDK exports `parseModuleManifestJson`, `checkEngineCompatibility` and `isSafeModulePath`
from `@jarvis/sdk`. They are the authority for manifest shape, engine range and safe paths.
Use `validateModuleDirectory` from `@jarvis/modules` to check the actual files as well.
Unknown manifest fields are errors. Markdown is referenced by the manifest, with no Codex
skill frontmatter or automatic invocation contract.

## Guidance and execution

A skill guides conversation. It cannot grant permissions or start a process. A host must
select it deliberately and treat `ActiveModule.skills[].untrustedText` as untrusted input.
Host consent rules still apply if a model receives the conversation. This template has no
tools, provider configuration, persistent storage or executable code.

If your module needs MCP execution, review that as a separate change. Declare only the
capabilities and exact resources its tools need, and bind each tool to a declared capability.
The manifest requests access; it does not grant it. Executable files must be declared in an
MCP stdio transport. Runtime grants, trusted confirmation and process restrictions belong to
the host and executor. A skill cannot authorize account access or override those decisions.

## Validate, pack and install

Use a Node 22.13+ development environment that already provides the matching `@jarvis/sdk`
and `@jarvis/modules` packages. These are JavaScript package exports, not published module
CLI commands. `scaffoldModule` is also available for a new empty directory; copying this
template preserves its useful example instead. Review all source files and their provenance
before packing. A digest proves content identity, not publisher trust or a sandbox.

The following ES module uses an absolute source directory, a new artifact filename outside
it and an isolated, owner-only store root. Supply those paths as the three arguments to
your script. The store path must have no symbolic links or ancestors writable by others.
Never point a reproduction at your normal profile. Fallible operations return `Result`;
check `ok` before using `value`.

```js
import { isAbsolute } from "node:path";
import { ModuleStore, packModule, readArtifact, validateModuleDirectory } from "@jarvis/modules";

function value(result) {
  if (!result.ok) throw new Error(JSON.stringify(result.error));
  return result.value;
}

const [source, artifactFile, storeRoot] = process.argv.slice(2);
if (![source, artifactFile, storeRoot].every((path) => typeof path === "string" && isAbsolute(path))) {
  throw new Error("Supply absolute source, artifact and disposable store paths.");
}
const report = value(await validateModuleDirectory(source));
if (!report.compatibility.compatible) throw new Error("Unsupported engine version.");
const packed = value(await packModule(source, artifactFile));
const pin = { module: packed.module, version: packed.version, sha256: packed.sha256 };
const inspected = value(await readArtifact(artifactFile, pin));
console.log({ pin, files: inspected.content.files, manifest: inspected.content.manifest });
// Review the printed identity and source before continuing to enable.
const store = value(await ModuleStore.open(storeRoot));
value(await store.install({ ...pin, artifactFile, source: { kind: "local" } }));
console.log(store.list()); // Installed disabled, with no approvals.
value(await store.enable(pin.module));
const active = store.snapshot().modules.find((entry) => entry.id === pin.module);
if (!active) throw new Error("Module did not become active.");
console.log({ skills: active.skills.length, servers: active.mcpServers.length });
value(await store.verify(pin.module));
value(await store.disable(pin.module));
if (!active.signal.aborted) throw new Error("Old active entry was not invalidated.");
value(await store.remove(pin.module));
console.log({ installed: store.list().length, active: store.snapshot().modules.length });
```

This is a synthetic developer journey with reviewed source, not a consent interface. A real
installer must show the inspected identity to the person and wait for their explicit choice
before enabling. Pack twice into two fresh files and compare bytes and SHA-256 digests for
reproducibility. `packModule` refuses to overwrite an existing output. Keep the `.jmod`
outside source control and outside the source directory. Use the packer rather than writing
artifact JSON or encoding file contents yourself.

## Updates, revocation and removal

Pin module id, version and artifact SHA-256 together. All packed file bytes and executable
bits contribute to the digest, including documentation. Any such change invalidates the
old pin even at the same version. Publish a new version for changed content. Hidden entries
are skipped by the packer; keep required code and data in visible regular files.

`store.update(newPin)` accepts an install request with `artifactFile` and `source`, just
like `install`. An update or rollback leaves the module disabled and clears approvals.
Keep the previous artifact and pin for rollback through `update`; the store does not keep
superseded versions. Reinspect changed content, enable deliberately and obtain new capability
approvals if applicable. `store.approve(id, capabilityId, artifactDigest)` exposes declared
tools only; it is not a runtime grant. `store.revoke(id, capabilityId)` withdraws that
approval and invalidates active users. This example declares none, so it needs neither
approval nor capability revocation. Use `disable(id)` to withdraw its guidance.

Disable, remove, update, revocation and integrity failure abort active entries' signals.
Hosts must honor those signals and use fresh snapshots. Other processes need `refresh()`
to observe changes, so route urgent revocation through the running host. `remove(id)`
forgets the module and deletes its installed files. It does not erase host conversations,
provider records or independently stored user data. Remove only your own disposable files
after a reproduction and verify their absence.

## Verification and limits

PASS in local reproduction with SDK 0.1.0 and the offline module-store API: validation,
two byte-identical packs, digest inspection, disabled install, enable with one untrusted
skill and zero servers or approvals, reopen, disable with signal invalidation and removal
with no installed files remaining. A copy renamed to `example.study-notes` with different
skill text passed the same journey and the JavaScript example above. Wrong digests returned
`digest_mismatch`, a missing skill returned `missing_reference`, and an unsafe skill path
returned `invalid_manifest` with `unsafe_path`. The active install remained usable and its
stored state stayed unchanged after rejected inputs. Repeat these checks after edits.

These checks do not prove model adherence, automatic host selection, provider consent,
physical voice behavior or OS sandboxing. Those are NOT VERIFIED here. Review skill
behavior with a separately consented host before claiming those capabilities. Change the
manifest and its linked Markdown together when extending the example; recheck every host
consumer of the changed declaration. The next extension is another skill-only catalog
module, using this same SDK and store contract rather than a new loader.

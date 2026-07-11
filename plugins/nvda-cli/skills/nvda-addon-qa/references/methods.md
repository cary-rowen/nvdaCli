# NVDACli 0.1.0 method reference

Use `python <plugin-root>\scripts\nvdacli.py --compact METHOD key=value`. The installed server's `capabilities` result is authoritative if it differs from this file.

## Contents

- [Conventions](#conventions)
- [Local lifecycle commands](#local-lifecycle-commands)
- [Status and snapshots](#status-and-snapshots)
- [Accessible objects](#accessible-objects)
- [History and events](#history-and-events)
- [Input and observation](#input-and-observation)
- [Speech, synth, and braille](#speech-synth-and-braille)
- [Logs and configuration](#logs-and-configuration)
- [Add-ons and NVDA lifecycle](#add-ons-and-nvda-lifecycle)
- [Screenshots and escape hatch](#screenshots-and-escape-hatch)

## Conventions

- Parameters are a JSON object. CLI `key=value` values become JSON when valid. For nested objects in Windows PowerShell, prefer `--json @file.json` or pipe JSON to `--json '@-'` rather than relying on inline quote preservation.
- Server methods reject unknown parameter names before executing. Use the `parameters` map returned by `capabilities` instead of guessing after an invalid-parameter error.
- Object `ref` accepts `focus`, `foreground`, `navigator`, `mouse`, `caret`, `desktop`, or a returned handle such as `o12`. Handles expire after 10 minutes of inactivity and are cleared on a secure desktop.
- Object results include a handle, class, name, role, value, description, states, location, shortcut, process/window data, `appName`, and `appPath`. Detailed results also include relations, actions, position information, and available UIA/IA2 fields.
- Input methods share optional `count=1`, `intervalMs=0`, `wait=true`, and `timeout=10` parameters. `wait=true` waits for NVDA's queues and watchdog state to become idle.
- History entries have `seq`, Unix `time`, `kind`, and `data`. Kinds are `beep`, `braille`, `event`, `lifecycle`, `speech.attempt`, `speech.canceled`, `speech.paused`, `speech.queued`, `synth.done`, `synth.speak`, and `wave`.
- The bridge removes its listener and discovery file on a secure or locked desktop. In-flight cooperative waits are canceled; an NVDA main-thread API that has already started may finish before cancellation takes effect.
- Client request deadlines and disconnects cancel cooperative waits. Already-running NVDA main-thread APIs cannot be forcibly interrupted.
- The client gives the server a brief response grace after `--rpc-timeout`. If a transport timeout reports `requestSent=true`, a state-changing method may still have completed; inspect current state before retrying it.
- Responses are limited to 8 MiB. History, trees, log fragments, and provider strings have lower method-level budgets so callers can page or narrow results.

## Local lifecycle commands

These are implemented by the CLI rather than returned by server `capabilities`:

| Method | Parameters | Result / use |
| --- | --- | --- |
| `discover` | None | List authenticated, live endpoints and instance metadata without exposing tokens. |
| `wait-ready` | `timeout=30`, `interval=0.1` | Wait for any authenticated endpoint; use after an external NVDA launch. |
| `restart-ready` | `timeout=30`, `interval=0.1`, plus optional `delayMs`, `disableAddons`, `debugLogging` | Request `nvda.restart`, exclude the old process identity, and wait for a newly authenticated endpoint. |

## Status and snapshots

| Method | Parameters | Result / use |
| --- | --- | --- |
| `ping` | None | Readiness, restricted state, add-on/NVDA versions, PID, uptime, and history cursor. |
| `capabilities` | None | Method names, allowed parameter names, history kinds, resource limits, transport, and unsafe-Python warning. |
| `status` | None | NVDA process/config, speech/synth, braille, focus/foreground/navigator/mouse objects, log and event-capture state, and cursor. |
| `snapshot` | `root=foreground`, `maxDepth=4`, `maxNodes=250`, `maxChildren=50`, `timeoutMs=1500`, `maxBytes=2097152`, optional `since`, `historyLimit=200`, `historyMaxBytes=1048576` | One bounded status, object-tree, and history bundle. Tree data is limited to 4 MiB in snapshots. Without `since`, history contains the newest entries; with it, history starts after that cursor. |

## Accessible objects

| Method | Parameters | Result / use |
| --- | --- | --- |
| `object.get` | `ref=focus` | Detailed serialization of one object. |
| `object.atPoint` | `x`, `y` | Detailed object at screen coordinates. |
| `object.navigate` | `ref=focus`, required `relation` | Follow `parent`, `container`, `firstChild`, `lastChild`, `next`, `previous`, or the corresponding `simple*` relation. |
| `object.focus` | `ref=focus` | Set system focus to the object and return it. |
| `object.navigator` | `ref=focus` | Set NVDA's navigator object and return it. |
| `object.action` | `ref=focus`, `action=0`, `fallbackClick=false` | Perform an action by index or exact action name; optionally click the object center if the action is unavailable. |
| `object.text` | `ref=focus`, `maxChars=100000` | Read only the requested prefix instead of materializing the full document. Returns `returnedLength`, exact `totalLength` when not truncated, and `truncated`. Maximum is 1,000,000 characters. |
| `object.tree` | `ref=foreground`, `maxDepth=4`, `maxNodes=250`, `maxChildren=50`, `maxBytes=2097152`, `timeoutMs=1500` | Bounded child tree with node/byte counts and explicit truncation reasons. Maximum serialized node budget is 6 MiB. |
| `object.find` | `ref=foreground`, optional literal `query`, `role`, `className`, `appName`, `caseSensitive=false`, `maxResults=20`, `maxDepth=8`, `maxNodes=1000`, `maxChildren=100`, `timeoutMs=2500` | Search names, values, and descriptions plus optional exact role/class/app filters. |
| `object.wait` | All `object.find` parameters plus `timeout=10`, `interval=0.1` | Poll until at least one matching object exists or raise `CommandTimeout`. |

Keep trees small. Use a returned handle to inspect or act on a specific match instead of repeatedly walking the desktop.

## History and events

| Method | Parameters | Result / use |
| --- | --- | --- |
| `history.cursor` | None | Current monotonically increasing history sequence. Record it before an action. |
| `history.get` | `since=0`, optional `kinds` string/list, literal `contains`, `limit=200`, `latest=false`, `maxBytes=4194304` | Entries after `since`. Returns `cursor`, pagination `nextCursor`, `oldestSequence`, `historyLost`, retained and returned byte counts, `nextItemBytes`, and truncation state. Set `latest=true` to return the newest matching entries. |
| `history.wait` | `since=<current cursor>`, optional `kinds`, literal `contains`, `timeout=10`, `minimumCount=1`, `quietMs=0`, `allowTimeout=false`, `limit=200`, `maxBytes=4194304` | Wait for matching output and optionally for a quiet period; `allowTimeout=true` returns partial evidence with the same retention, byte-budget, and pagination metadata. |
| `history.clear` | Optional `kinds` string/list | Remove all or selected history kinds and return removal count plus cursor. |
| `events.configure` | `include=null`, `exclude=["mouseMove"]` | Event capture starts disabled. Pass named events in `include`, `include=null` for all except exclusions, or `include=[]` to disable it again. |

Prefer a saved cursor over clearing when other concurrent observations matter. Continue pagination from `nextCursor`, not the response-wide `cursor`. If `historyLost=true`, repeat the bounded action because some requested evidence is no longer retained. History is bounded to 4,000 entries and 32 MiB; an individual entry above 1 MiB is replaced by a bounded preview.

For a multi-step PowerShell flow, capture the cursor before input and keep intermediate CLI output out of the terminal:

```powershell
$cursor = (python $NVDACLI --compact history.cursor | ConvertFrom-Json).cursor
$inputResult = python $NVDACLI --compact input.gesture name=NVDA+f7
python $NVDACLI --compact history.wait since=$cursor kinds=speech.queued timeout=5
```

For multiple kinds, avoid inline JSON quoting in Windows PowerShell 5.1:

```powershell
$params = @{kinds = @("speech.queued", "braille"); latest = $true; limit = 50} | ConvertTo-Json -Compress
$params | python $NVDACLI --compact --json '@-' history.get
```

## Input and observation

| Method | Parameters | Result / use |
| --- | --- | --- |
| `input.gesture` | Required `name` plus shared input parameters | Emulate an NVDA keyboard gesture through `inputCore`; use names such as `NVDA+t`. |
| `input.gesture.resolve` | Required `name` | Resolve the script that would receive the gesture in the current focus context, including module, qualified name, owner, and metadata. |
| `input.key` | Same as `input.gesture` | Alias for `input.gesture`. |
| `input.rawKey` | Required `name` plus shared input parameters | Send the physical key gesture directly, bypassing NVDA gesture emulation. |
| `input.type` | Required `text` plus shared input parameters | Type Unicode text through NVDA's braille-input character path. |
| `mouse.move` | Required `x`, `y` plus shared input parameters | Move the Windows pointer. |
| `mouse.click` | `button=primary`, `clicks=1` plus `intervalMs`, `wait`, `timeout` | Click primary, secondary, or middle button up to 20 times. |
| `mouse.drag` | Required `fromX`, `fromY`, `toX`, `toY`; `button=primary` plus shared input parameters | Hold primary, secondary, or middle button while moving between two points; always attempts to release the button if movement fails. |
| `mouse.scroll` | Required non-zero `steps`, `vertical=true` plus shared input parameters | Scroll vertically or horizontally. Positive steps move up or right; negative steps move down or left. `abs(steps) * count` is limited to 1,000 wheel steps. |
| `clipboard.get` | None | Clipboard text and length. |
| `clipboard.set` | Required non-empty `text` | Replace clipboard text. |
| `wait.idle` | `timeout=10` | Wait for NVDA's event queue and core watchdog state to become idle. |
| `observe.gesture` | Required `name`; optional `kinds`, shared input parameters, `idleTimeout=10`, `outputTimeout=2`, `minimumCount=1`, `quietMs=700`, `limit=500`, `captureLog=false`; with capture enabled, optional `level`, `categories`, `logMaxBytes=2097152` | Atomically resolve and run one gesture. Returns `input`, `resolution` (including `script.name`), `startCursor`, `history`, `state`, and optional `log`. Log parameters are rejected unless `captureLog=true`. Use `minimumCount=0` for state-only actions. |

Use `observe.gesture` for the common “act once and collect evidence” path. It avoids the race caused by calling `history.wait` without a cursor after the action has already completed. Input methods already wait when `wait=true`; do not add a separate `wait.idle` unless the action deliberately used `wait=false`.

`input.type` limits `len(text) * count` to 10,000 characters. Use smaller intentional chunks for large editor tests.

When the focused application is a terminal, assign CLI responses to variables until observation finishes. Otherwise NVDA may record the CLI's own JSON output as application speech or events.

## Speech, synth, and braille

| Method | Parameters | Result / use |
| --- | --- | --- |
| `speech.get` | None | Speech mode, pause/cancel state, and current synth settings. |
| `speech.mode.set` | Required `mode` | Set an NVDA `SpeechMode` by case-insensitive enum name. |
| `speech.cancel` | None | Cancel queued speech. |
| `synth.list` | None | Available synth names and descriptions. |
| `synth.get` | None | Active synth, language, and supported setting IDs/values/defaults. |
| `synth.set` | Required `name`, `save=false` | Activate a synth and optionally persist configuration. |
| `synth.setting.set` | Required `setting`, required JSON `value`, `save=false` | Set one supported synth property and optionally save. |
| `braille.get` | None | Enabled state, active display, size/dimensions, tether, raw text, and cells. |
| `braille.display.list` | None | Available braille display drivers. |
| `braille.display.set` | Required `name`, `save=false` | Activate a braille display and optionally save. |

Speech, synth, braille, beep, and wave activity is also available through history.

## Logs and configuration

| Method | Parameters | Result / use |
| --- | --- | --- |
| `log.get` | None | Log path, size, configured/effective level, supported levels, forced state, debug categories, and capture state. |
| `log.level.set` | Required `level`, `save=false` | Set one of the `supportedLevels` returned by `log.get`. |
| `log.categories.set` | Required `categories` object, `save=false` | Set selected booleans from the `debugCategories` returned by `log.get`. Unknown names fail. |
| `log.capture.start` | Optional `level`, `categories={}` | Temporarily override the effective level and selected category cache entries without writing an NVDA profile, then mark NVDA's native fragment start. Returns `captureId`. |
| `log.capture.stop` | Optional matching `captureId`, `maxBytes=2097152` | Return a UTF-8 tail of the fragment with byte counts and restore normal logging behavior. |
| `log.capture.cancel` | Optional matching `captureId` | Discard the fragment and restore prior logging configuration. |
| `log.tail` | `maxBytes=262144`, `lines=200`, optional `contains` | Return a bounded UTF-8-decoded tail, optionally filtered by literal substring. Use `--raw` for plain text. |
| `config.get` | Required dotted/list `path` | Read an explicit NVDA configuration value. |
| `config.set` | Required `path`, required JSON `value`, `save=false` | Set one explicit value; logging-level changes take effect immediately. |
| `config.save` | None | Persist the current NVDA configuration. |

Available levels and detailed categories depend on the running NVDA version. Prefer `log.capture.*` because it does not persist temporary settings. An NVDA configuration reset cancels an active capture. Do not change logging settings from NVDA's UI or another add-on while a capture is active; concurrent writes to the same cached category cannot be made fully transparent. `DEBUG_UNREDACTED`, when available, may expose sensitive text.

## Add-ons and NVDA lifecycle

| Method | Parameters | Result / use |
| --- | --- | --- |
| `addon.list` | Optional exact `name`, `refresh=false` | Installed/pending add-on metadata, compatibility, enablement, running state, and restart requirement. Prefer the exact manifest name instead of listing every add-on. |
| `addon.install` | Required absolute/local `path`, `allowIncompatible=false` | Validate and stage an `.nvda-addon`; optionally apply a permitted compatibility override. A same-name pending install is canceled before extracting the new package, preventing mixed retry contents. Use CLI `--rpc-timeout 130`. |
| `addon.remove` | Required `name` | Cancel same-name pending installs and mark every installed version for removal. The result distinguishes immediate cancellation from restart-required removal. |
| `addon.enable` | Required `name`, `allowIncompatible=false` | Enable an add-on, optionally applying a permitted compatibility override. |
| `addon.disable` | Required `name` | Disable an add-on. |
| `nvda.restart` | `delayMs=300`, `disableAddons=false`, `debugLogging=false` | Schedule restart. Prefer local `restart-ready`, which safely distinguishes the replacement endpoint. |
| `nvda.quit` | `delayMs=300` | Schedule NVDA exit. No endpoint returns until NVDA is launched again. |

After install, enable, disable, or remove, call local `restart-ready timeout=30` before asserting the resulting add-on state.

## Screenshots and escape hatch

| Method | Parameters | Result / use |
| --- | --- | --- |
| `screen.capture` | Optional `ref`, or `region={left,top,width,height}`, optional absolute `path` | Save a PNG and return path, byte size, and region. `ref` and `region` are mutually exclusive. With no target, capture the virtual desktop. The limit is 40 million pixels and 20,000 pixels per side. |
| `unsafe.python` | Required `code`, `mode=eval` | Evaluate or execute up to 64 KiB on NVDA's main thread. `exec` returns the local variable `result`. |

`unsafe.python` exposes Python builtins plus `addonHandler`, `api`, `braille`, `config`, `core`, `focus`, `foreground`, `globalVars`, `inputCore`, `log`, `navigator`, `speech`, and `synthDriverHandler`. Use it only for a missing test primitive and include the code in the evidence.

---
name: nvda-addon-qa
description: Inspect NVDA or run automated QA for NVDA add-ons through the NVDACli local bridge. Use when Codex needs to inspect NVDA state or the accessible UI tree; simulate keyboard, text, mouse, or object actions; verify speech, braille, events, tones, or logs; reproduce or diagnose an NVDA interaction bug; collect structured failure evidence; or build, install, upgrade, enable, disable, remove, or smoke-test an NVDA add-on.
---

# NVDA add-on QA

Resolve the loaded plugin root, then use its standard-library client; do not assume the target repository contains NVDACli. Derive the root from the exact loaded `SKILL.md` path by finding its `nvda-cli` ancestor containing `.codex-plugin\plugin.json`; never construct a cache path from marketplace or version names:

```powershell
$NVDACLI = "<plugin-root>\scripts\nvdacli.py"
python $NVDACLI --compact discover
```

For a routine preflight, run `discover` immediately, select an endpoint with `--pid` only when needed, and run `ping`. Do not read or search NVDACli client/server source or the method reference unless a command fails, a method is unknown, or the task is diagnosing NVDACli itself.

Call `wait-ready timeout=30` only when `discover` returns no endpoint and NVDA is starting or restarting externally. If none becomes ready, report that the NVDACli NVDA add-on needs its one-time installation or enablement. Do not invent another transport.
Treat live `capabilities` as authoritative, but call it only when the installed version or a needed method is unknown, or after an unsupported-method or invalid-parameter error. Its `parameters` map is the source of truth; do not retry guessed spellings. It is not a routine preflight command.

## Choose the requested scope

- For inspection or diagnosis, stay read-only: do not build, install, restart, change configuration, or clean up add-ons unless the user requested it.
- For an install, upgrade, removal, or full QA request, run only the requested lifecycle stages.
- If `discover` returns several endpoints, select one with `--pid` and keep using that selector. The CLI refuses ambiguous implicit selection.
- For a burst of commands against one stable NVDA process, reuse the returned `connection` path with `--connection`; this skips a discovery probe on each call. Discard it after restart and use the new path returned by `restart-ready`.

## Run the requested add-on lifecycle

1. Read the target repository instructions and build the target add-on with its documented command.
2. Record `status` and `addon.list name=<manifestName>` before changing NVDA.
3. Install the absolute `.nvda-addon` path with `--rpc-timeout 130 addon.install`, then use local `restart-ready timeout=30`; it requests the restart and accepts only a newly authenticated endpoint rather than the still-running old PID. Also use `restart-ready` after enable, disable, or remove operations.
4. Confirm the expected version and enabled state with the same filtered `addon.list` call.
5. Put NVDA and the application in a known state. Prefer gestures and focused, bounded object queries.
6. Perform the smallest action and assert user-observable evidence. A successful RPC alone is not a passing test.
7. Restore changed configuration. Remove or disable the target add-on only when the requested lifecycle includes cleanup.

For one gesture, use the atomic observation command instead of separate clear/start/input/wait/get/stop calls:

```powershell
$params = @{name = "NVDA+t"; kinds = @("speech.queued")} | ConvertTo-Json -Compress
$result = $params | python $NVDACLI --compact --json '@-' observe.gesture | ConvertFrom-Json
$speechItems = @($result.history.items | Where-Object { $_.kind -eq "speech.queued" })
[pscustomobject]@{
  script = $result.resolution.script.name
  speechCount = $speechItems.Count
  speechText = @($speechItems | ForEach-Object { @($_.data.sequence | Where-Object { $_ -is [string] }) -join "" })
} | ConvertTo-Json -Compress
```

`observe.gesture` records the cursor before input, resolves the script that will receive the gesture, and waits for NVDA by default. Add `captureLog=true` only when log evidence is needed; temporary logging is then restored automatically. Set `minimumCount=0` for a state-only action that is not expected to produce output. Project the returned fields needed for the assertion instead of echoing the entire result.

Pass scalars as `key=value`. Values that parse as JSON become JSON values. For nested parameters, prefer `--json @file.json` or pipe JSON to `--json '@-'`; inline JSON quoting is unreliable in Windows PowerShell 5.1. Use `--pid` when `discover` reports several NVDA processes.

PowerShell array example:

```powershell
$params = @{kinds = @("speech.queued", "braille"); limit = 50; latest = $true} | ConvertTo-Json -Compress
$params | python $NVDACLI --compact --json '@-' history.get
```

## Inspect efficiently

- Start with one of `status`, `snapshot root=focus`, or `object.get ref=focus`; do not collect all three without a reason.
- Bound every `object.tree` by depth, children, nodes, and time. Expand only the useful branch.
- Prefer `object.find` and `object.wait` over repeatedly dumping the desktop.
- Use `object.action` for an accessible action; use input simulation when the behavior under test is specifically keyboard or mouse interaction.
- Event capture starts disabled. Enable only the named events needed for a bounded test window, then call `events.configure include=[]` to disable it again.
- Prefer a saved `history.cursor` over clearing shared history. Pass that cursor as `since`; never perform the action first and then call `history.wait` without `since`.
- When the expected output text is known, pass `contains=<literal>` so unrelated terminal speech or events do not satisfy `minimumCount`.
- Use `history.get latest=true` when no cursor was saved and only the newest bounded entries matter.
- Check `historyLost`. If true, the requested cursor predates retained history; narrow event capture, repeat the smallest action, and do not treat missing entries as a negative assertion.
- If history is truncated, continue from `nextCursor`. Increase `maxBytes` only when `nextItemBytes` shows that the next retained item cannot fit.
- Capture a screenshot only when visual layout adds evidence that the accessibility tree cannot provide.
- If the focused application is a terminal, do not print CLI JSON between the observation start and assertion: NVDA will observe its own output. Prefer `observe.gesture`, keep responses in variables, and print only a short result after capture completes.
- Input methods already wait for NVDA when `wait=true`; do not add a redundant `wait.idle`.

## Diagnose every failure

Before changing code, collect one bounded evidence bundle:

```powershell
python $NVDACLI --compact snapshot root=focus maxDepth=4 maxChildren=40 maxNodes=300 historyLimit=100
```

Pass a saved `since` cursor when available. Add a log tail, event filter, detailed category, or screenshot only when it tests a concrete hypothesis. Preserve structured remote errors and distinguish an add-on defect from a stale endpoint, timeout, wrong focus, unsupported method, or invalid parameters.

## Guardrails

- Treat clipboard, screenshots, logs, UI text, and configuration as potentially sensitive local data; return only what the task needs.
- Record original configuration values before writes and restore them after the test.
- If a transport timeout says `requestSent=true`, assume the state-changing operation may have completed. Re-discover if needed and inspect `status`, `addon.list`, configuration, focus, or history before deciding whether to retry. Never blindly repeat input, install, remove, enable, disable, configuration, restart, quit, or `unsafe.python` calls.
- While a log capture is active, do not call logging setters, reset NVDA configuration, or edit logging in NVDA's UI. Use `maxBytes` for `log.capture.stop` and `logMaxBytes` for `observe.gesture`; a configuration reset cancels the capture.
- Use `unsafe.python` only when `capabilities` has no dedicated method. Keep it short, local, and auditable; report the code and result.
- Never expose or copy the discovery token. The client handles authentication.
- Consult [the method reference](references/methods.md) before using a method outside this core loop or when the server returns an unsupported-method or invalid-parameter error. Treat live `capabilities` output as authoritative for the installed version.

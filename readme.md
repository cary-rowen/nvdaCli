# NVDACli

NVDACli provides a local automation interface for NVDA. It exposes NVDA state, accessible objects, input, speech, braille, events, logs, configuration, screenshots, and add-on lifecycle operations as structured JSON.

It is designed for automated NVDA add-on testing, accessibility diagnostics, and reproducible interaction checks.

## Components

| Component | Release asset | Purpose |
| --- | --- | --- |
| NVDA add-on | `nvdaCli-<version>.nvda-addon` | Runs the local bridge inside NVDA. |
| Codex plugin | `nvdacli-<version>-codex-plugin.zip` | Provides the `nvda-addon-qa` Skill and bundled CLI. |
| Standalone CLI | `nvdacli.py` | Provides direct access for scripts and other automation tools. |

## Capabilities

- Inspect NVDA, focus, foreground windows, navigator and mouse objects, synth, braille, configuration, and add-on state.
- Read, search, wait for, navigate, focus, and act on accessible objects with bounded traversal.
- Send NVDA gestures, raw keys, text, mouse actions, scrolling, and clipboard operations.
- Capture speech, synthesizer output, braille, events, tones, wave playback, and logs with sequence cursors.
- Install, enable, disable, remove, and inspect add-ons; restart or quit NVDA.
- Capture screenshots and execute Python inside NVDA for advanced local automation.

Run `capabilities` for the method and parameter set supported by the installed add-on.

## Requirements

- Windows with NVDA 2026.1 or later.
- Python 3.13 for the CLI.

## Installation

### 1. Install the NVDA add-on

Download `nvdaCli-<version>.nvda-addon` from the [latest release](https://github.com/cary-rowen/nvdaCli/releases/latest), open it, confirm installation, and restart NVDA.

### 2. Install the Codex plugin

Extract `nvdacli-<version>-codex-plugin.zip` to `C:\Tools\NVDACli`, then run:

```powershell
codex plugin marketplace add C:\Tools\NVDACli
codex plugin add nvda-cli@nvdacli
```

Start a new Codex thread, then invoke `$nvda-addon-qa`.

Example requests:

```text
Use $nvda-addon-qa to inspect the current NVDA state.
Use $nvda-addon-qa to build, install, and smoke-test the NVDA add-on in this repository.
Use $nvda-addon-qa to reproduce this issue and return focused UI, speech, and log evidence.
```

### Optional: use the CLI without Codex

For direct scripting, download `nvdacli.py` and call it by path:

```powershell
$NVDACLI = "C:\Tools\NVDACli\nvdacli.py"
python $NVDACLI discover
python $NVDACLI ping
```

## CLI

```text
python $NVDACLI [options] METHOD [key=value ...]
```

Common options:

- `--compact`, `--pretty`, or `--raw`: select output format.
- `--pid PID`: select an NVDA process when several endpoints exist.
- `--connection FILE`: reuse a discovered endpoint until NVDA restarts.
- `--rpc-timeout SECONDS`: set the connection and server execution deadline.
- `--json OBJECT`, `--json @file.json`, or `--json '@-'`: pass arrays or nested parameters.

`key=value` values are parsed as JSON when possible. Unknown parameter names are rejected before the method runs.

Exit codes are `0` for success, `2` for usage errors, `3` for discovery errors, `4` for transport errors, and `5` for method errors.

If a timeout reports `requestSent=true`, inspect current state before retrying a state-changing method because the operation may already have completed.

## Examples

Inspect NVDA and the focused UI:

```powershell
python $NVDACLI status
python $NVDACLI snapshot root=focus maxDepth=3 maxChildren=30 maxNodes=150
```

Observe one gesture and its speech:

```powershell
python $NVDACLI observe.gesture name=NVDA+t kinds=speech.queued
```

Capture a log fragment around an operation:

```powershell
$capture = python $NVDACLI --compact log.capture.start | ConvertFrom-Json
# Perform the operation under test.
python $NVDACLI log.capture.stop captureId=$($capture.captureId)
```

Install a test build and wait for the replacement NVDA process:

```powershell
python $NVDACLI --rpc-timeout 130 addon.install 'path=C:\path\to\targetAddon-1.0.0.nvda-addon'
python $NVDACLI restart-ready timeout=30
python $NVDACLI addon.list name=targetAddon refresh=true
```

See the [method reference](https://github.com/cary-rowen/nvdaCli/blob/master/plugins/nvda-cli/skills/nvda-addon-qa/references/methods.md) for all methods and parameters.

## Development

Source builds require Python 3.13, [uv](https://docs.astral.sh/uv/), and GNU gettext.

```powershell
uv sync
uv run python -m unittest discover -s tests
uv run scons
```

Use `uv run scons pot` when translatable strings change.

## Security

The bridge listens only on IPv4 loopback and uses a random token for each NVDA process. It removes its listener and discovery file while Windows is locked or a secure desktop is active.

Processes running as the same Windows user can potentially control NVDA and access local UI text, clipboard data, screenshots, logs, and configuration through the bridge. Use NVDACli only in a trusted development session.

Requests, responses, retained history, input size, UI traversal, screenshots, and log fragments are bounded. Responses are limited to 8 MiB.

## Troubleshooting

- **No endpoint:** confirm that the NVDACli add-on is installed and enabled, restart NVDA, then run `wait-ready timeout=30`.
- **Several endpoints:** run `discover` and select one with `--pid`.
- **Stale endpoint after restart:** discard the old connection file or use `restart-ready`.
- **Large UI tree:** lower `maxDepth`, `maxChildren`, or `maxNodes`, or use `object.find`.
- **Truncated history:** continue from `nextCursor`; increase `maxBytes` only when needed.

## License

Copyright (C) 2026 Cary Rowen.

NVDACli is distributed under the GNU General Public License, version 2 or later. See `COPYING.txt`.

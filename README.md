# conso-beep

Room-aware chimes for CLI agents. Run `conso-beep --help` for flags, or see [examples/usage.sh](examples/usage.sh).

## Install

Python 3.10+: `pip install -e .`

X11 needs `libXss.so.1` and `libXinerama.so.1`.

## Hooks

Run `python -S /path/to/conso-beep/conso_beep/__main__.py hook <name>`. Use a full Python path if hooks miss your venv.

| Harness | Command | Events |
| --- | --- | --- |
| Claude Code | `hook claude` | See [examples/claude-settings.json](examples/claude-settings.json) |
| `agy` | `hook antigravity` | `PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop` |
| `agy` status | `hook antigravity-status` | Pipe status JSON for permission beeps |
| Codex | `hook codex` | `UserPromptSubmit`, `PermissionRequest`, `PostToolUse`, `Stop` |

OpenCode V2: wrap [opencode.js](opencode.js) with `Plugin.define(plugin)` from `@opencode/plugin/tui`. Set `CONSO_BEEP_PYTHON` to choose Python.

## Features

- Daemon on port `47392` plays beeps and serves a dashboard.
- Notes are `semitones,vol,beats` at 96 BPM; `--auto-key` and `--mic` follow music into 72–128 BPM.
- `--mic` matches the room's key and volume, or uses the default root over speech.
- Chimes pan to your terminal's screen and muffle on other desktops.
- `--wait-idle` waits up to 5s for a typing pause.
- `--cooldown` delays playback (default 10s); `--clear` cancels queued beeps per `--session ID`.

## Privacy

- `--mic` keeps 30s of audio in memory only.
- macOS needs Screen Recording and Accessibility.
- Wayland `--wait-idle` needs the `input` group; key data is discarded.

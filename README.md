# conso-beep

Room-aware chimes for CLI agents. Run `conso-beep --help` for flags.

## Install

Python 3.10+: `pip install -e .`

X11 needs `libXss.so.1` and `libXinerama.so.1`.

## Use

- [examples/usage.sh](examples/usage.sh): CLI calls.
- [examples/claude-settings.json](examples/claude-settings.json): Claude Code hooks. Each runs `python -S /path/to/conso-beep/conso_beep/__main__.py hook claude`.
- `agy`: point `PreInvocation`, `PreToolUse`, `PostToolUse` and `Stop` at `python -S /path/to/conso-beep/conso_beep/__main__.py hook antigravity` (prints `{"decision": "allow"}` on `PreToolUse` and `Stop`, `{}` otherwise). For permission beeps, pipe the status line JSON to `... hook antigravity-status`; both share per-conversation markers in `<tempdir>/conso-beep-<user>/agy-<name>`.
- Codex: point `UserPromptSubmit`, `PermissionRequest`, `PostToolUse` and `Stop` at `... hook codex`.
- OpenCode V2: wrap [opencode.js](opencode.js) in a TUI plugin with `import { Plugin } from "@opencode/plugin/tui"`, `import { plugin } from "file:///path/to/conso-beep/opencode.js"` and `export default Plugin.define(plugin)`. Set `CONSO_BEEP_PYTHON` to pick the Python.
- Hooks may miss your venv, so use a full Python path.

A daemon on port `47392` plays beeps and serves a dashboard.

Notes are `semitones,vol,beats`. Beats is the gap to the next note, like `1/8` or `0.125`, at 96 BPM. When `--auto-key` or `--mic` hears music, the daemon follows the room's tempo, folded by octaves into 72-128 BPM.

## Features

- `--mic` matches the room's key, or plays the default root over speech. Volume tracks room noise.
- Chimes pan toward your terminal's screen. Other desktops sound muffled.
- `--wait-idle` waits for a typing pause, 5s at most.
- `--clear` drops queued beeps. Run it when a prompt is sent.
- Use the same `--session ID` for playback and clearing to give each tab its own queue within a terminal.
- `--cooldown` sets how long a beep waits before it plays. A clear in that time cancels it. The default is 10s.

## Privacy

- `--mic` keeps 30s of audio in memory. It is never saved or sent.
- macOS needs Screen Recording and Accessibility.
- Wayland `--wait-idle` needs the `input` group. Key data is thrown away.

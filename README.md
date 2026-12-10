# conso-beep

Ambient-aware audio chimes and a live mic dashboard for CLI workflows and Claude Code hooks. Run `conso-beep --help` for all flags.

## Install

Python 3.10+.

```bash
pip install -e .
```

On X11 Linux, install `libXss.so.1` (typing pauses) and `libXinerama.so.1` (monitor panning).

## Usage

```bash
conso-beep --mic --melody done
conso-beep --root C5 -- 0,0.4,55 4,0.5,55 7,0.55,80
conso-beep --sync --root 440 -- -3,0.7,90
```

CLI calls post to a background daemon on `http://127.0.0.1:47392` (`--port` or `CONSO_BEEP_PORT`), starting it on demand (`--listen`) and opening the live dashboard there. The daemon exits after 10 idle minutes unless **Keep Alive** is enabled in the dashboard.

## Claude Code hooks

Add to `~/.claude/settings.json`, replacing `/abs/path/to/conso-beep` with the output of `which conso-beep` (`where conso-beep` on Windows) since hooks may not see your venv:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --mic --wait-idle --melody done"
          }
        ]
      }
    ],
    "Notification": [
      {
        "matcher": "permission_prompt",
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --mic --wait-idle --melody permission"
          }
        ]
      },
      {
        "matcher": "idle_prompt",
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --mic --wait-idle --melody idle"
          }
        ]
      },
      {
        "matcher": "elicitation_dialog",
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --mic --wait-idle --melody question"
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --clear"
          }
        ]
      }
    ],
    "PostToolUseFailure": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/abs/path/to/conso-beep --mic --wait-idle --melody tool-fail"
          }
        ]
      }
    ]
  }
}
```

## Features

- **Ambient audio**: `--mic` matches the room's musical key (`sine`) or avoids speech in `420-840 Hz` (`marimba`), scaling volume to room loudness from a rolling mic buffer. `--tone` and `--default-root` override the defaults.
- **Spatial awareness**: The daemon pans chimes toward your terminal's monitor (Windows, macOS, X11, Sway, Hyprland), muffles chimes from other desktops or background macOS tabs, and taps Force Touch trackpads on each tick. Hook calls send only process lineage and working directory, then exit immediately.
- **Typing pause & queueing**: `--wait-idle` waits for a pause in typing (relaxing over time and playing after 5s max). A newer beep from the same terminal session drops older queued ones.
- **Clear on new turn**: `--clear` drops this session's queued beeps. Run it on prompt submit: `UserPromptSubmit` (Claude Code, Codex), the `chat.message` plugin hook (opencode), or `PreInvocation` with `invocationNum` 0 (Antigravity).
- **Cooldown**: `--cooldown SECONDS` (default 5, 0 disables) is the minimum gap between beeps from the same terminal session; beeps queued during it collapse to the latest.
- **Key**: Notes snap to the root's major scale, so melodies stay in key.

## Platform setup & privacy

- **Microphone (`--mic`, `--auto-key`, `--avoid-speech`)**: Keeps the default mic open in a 30-second in-memory rolling buffer until the daemon exits. Audio stays in memory and is never saved or sent over the network, though an open stream triggers OS mic indicators and can switch Bluetooth headsets to hands-free mode.
- **macOS**: Grant your editor or terminal **Screen Recording** (window titles) and **Accessibility** (tab order), then restart it.
- **Linux Wayland (`--wait-idle`)**: Requires membership in the `input` group, which grants your user read access to `/dev/input/event*` devices. Devices are opened lazily only when `--wait-idle` or `/api/status` is used, and event bytes are discarded.

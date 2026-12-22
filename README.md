# conso-beep

Room-aware chimes for CLI agents. Run `conso-beep --help` for flags, or see [examples/usage.sh](examples/usage.sh).

## Install

Python 3.10+: `pip install -e .`

X11 needs `libXss.so.1` and `libXinerama.so.1`.

## Agents

agent-events turns agent hooks into events. Add this to `~/.agents/agent-events.toml`, with a Python that has the dependencies:

```toml
[conso-beep]
run = ["/path/to/python", "-S", "/path/to/conso-beep/conso_beep/__main__.py", "event"]
```

`event` reads one event on stdin. It also takes flags such as `--volume` and `--cooldown`. Alerts use `--mic` unless you pass `--root`, `--auto-key` or `--avoid-speech`; pass `--root C5` to keep the mic off.

## Features

- Daemon on port `47392` plays beeps and serves a dashboard.
- Notes are `semitones,vol,beats` at 96 BPM; `--auto-key` and `--mic` follow music into 72–128 BPM.
- `--mic` matches the room's key and volume, or uses the default root over speech.
- Agent chimes pan to the agent's screen and muffle on other desktops. Others play in the center unless `--pan` is given.
- `--wait-idle` waits up to 5s for a typing pause.
- `--cooldown` delays playback (default 10s); a new beep or `--clear` cancels queued ones with the same `--session ID`.

## Privacy

- `--mic` keeps 30s of audio in memory only.
- macOS needs Screen Recording and Accessibility.
- Wayland `--wait-idle` needs the `input` group; key data is discarded.

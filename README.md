# conso-beep

Ambient-aware audio tones and live mic dashboard. Run `python beep.py --help` for flags.

## Install

Python 3.10+.

```bash
pip install sounddevice numpy
```

On X11, typing pauses need `libXss.so.1` and monitor panning needs `libXinerama.so.1`.

## Layout

- `beep.py` — stdlib-only CLI and daemon dispatcher (`python -S` fast path).
- `audio.py` — DSP bell synthesis, mic analysis, and rolling `MicRing` telemetry.
- `daemon.py` — localhost HTTP server (`http://127.0.0.1:47392`), and playback worker.
- `dashboard.html` — live room status, quick controls, and a play panel with tone, pan, muffle, and ticks.
- `spatial.py` — Windows monitor panning and virtual-desktop muffling/ticks.
- `typing_idle.py` — Windows input-pause wait before playback.
- `tests/` — `unittest` suite (`python -m unittest discover -s tests -v`).

## How it works

- Requests send their melody to the background HTTP daemon on `http://127.0.0.1:47392`, starting it on demand (`--listen`). The daemon exits after 10 idle minutes unless `Keep Alive` is toggled in the dashboard. Pass `--sync` to play in-process with stderr logs.
- `--melody NAME` plays a built-in tone (`done`, `fail`, `tool-fail`, `permission`, `question`, `idle`, `auth`, `alert`).
- `--mic` matches pitch (or avoids speech in `450-900 Hz`) and scales volume to room loudness. After the first mic-mode request, the daemon keeps the microphone open until it exits (indefinitely with `Keep Alive` on).
- On Windows, macOS, X11, Sway, and Hyprland, the beep pans toward the terminal window's monitor. Beeps from other virtual desktops sound muffled, with one tick per desktop away. Anything undetectable plays centered and clear.
- On a Mac with a Force Touch trackpad, each tick also taps the trackpad.
- Playback waits for a pause in keyboard and mouse input. The longer a sound waits, the shorter the pause it needs.
- Permissions: macOS needs Screen Recording only to read window titles, used to tell apart two windows of the same app. Wayland typing pauses read `/dev/input`, which needs the `input` group.

## CLI

```bash
python beep.py --root C5 -- 0,0.4,55 4,0.5,55 7,0.55,80
python -S beep.py --mic --melody done
```

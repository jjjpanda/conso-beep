# conso-beep

Ambient-aware audio tones and live mic dashboard. Run `python beep.py --help` for flags.

## Install

Python 3.10+.

```bash
pip install sounddevice numpy
```

X11 needs `libXss.so.1` for typing pauses and `libXinerama.so.1` for panning.

## How it works

- Requests go to the daemon on `http://127.0.0.1:47392`, started on demand (`--listen`).
- It exits after 10 idle minutes, unless `Keep Alive`.
- `--sync` plays in-process.
- `--melody NAME` plays a built-in tone.
- `--mic` matches pitch or avoids speech (`450-900 Hz`).
- It scales volume to room loudness and keeps the mic open.
- The beep pans toward the terminal's monitor on Windows, macOS, X11, Sway, and Hyprland.
- Beeps from other desktops sound muffled.
- Force Touch trackpads tap on each tick.
- Playback waits for a pause in typing. Long waits need shorter pauses, and it plays anyway after 5 seconds.
- A newer beep from the same terminal session drops any older one still waiting.
- macOS needs Screen Recording to read window titles.
- Wayland typing pauses need the `input` group.

## CLI

```bash
python beep.py --root C5 -- 0,0.4,55 4,0.5,55 7,0.55,80
python -S beep.py --mic --melody done
```

## Tests

```bash
python -m unittest discover -s tests -v
```

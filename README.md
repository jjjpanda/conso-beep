# conso-beep

Ambient-aware audio tones and live mic dashboard. Run `python beep.py --help` for flags.

## Install

Python 3.10+.

```bash
pip install -e .
```

X11 needs `libXss.so.1` for typing pauses and `libXinerama.so.1` for panning.

## How it works

- Requests go to the daemon on `http://127.0.0.1:47392` (`--port` or `CONSO_BEEP_PORT`), started on demand (`--listen`).
- It exits after 10 idle minutes, unless `Keep Alive`.
- `--sync` plays in-process.
- `--melody NAME` plays a built-in tone.
- `--mic` matches pitch or avoids speech (`420-840 Hz`).
- `--tone` picks sine or marimba, and `--default-root` sets the root when there is no mic mode (and no `--root`), no mic, silence, or no clear quiet region.
- It scales volume to room loudness and keeps the mic open.
- The beep pans toward the terminal's monitor on Windows, macOS, X11, Sway, and Hyprland.
- Beeps from other desktops sound muffled.
- Force Touch trackpads tap on each tick.
- `--wait-idle` waits for a pause in typing. Long waits need shorter pauses, and it plays anyway after 5 seconds.
- A newer beep from the same terminal session drops any older one still queued.
- On macOS, give the editor Screen Recording (window titles) and Accessibility (tab order).
  Fully restart it after granting them.
- With macOS native tabs, background tabs sound muffled and pan by tab position.
- Wayland typing pauses need the `input` group.

## Privacy & permissions

- **Microphone (`--mic`, `--auto-key`, `--avoid-speech`)**: keeps the default mic open in a 30-second in-memory rolling buffer until the daemon exits (10 idle minutes, or indefinitely with `Keep Alive`). Audio stays in memory and is never saved or sent over the network, though an open stream triggers OS mic indicators and can switch Bluetooth headsets to hands-free mode.
- **Linux `input` group (Wayland `--wait-idle`)**: grants every process under your user read access to raw `/dev/input/event*` keyboard and pointer devices. `conso-beep` opens those devices lazily (only when `--wait-idle` or the dashboard status endpoint is used) and discards the event bytes; skip the `input` group if you do not want user-level raw input access.

## CLI

```bash
conso-beep --root C5 -- 0,0.4,55 4,0.5,55 7,0.55,80
python -m conso_beep --mic --melody done
python -S beep.py --mic --melody done
```

## Tests

```bash
python -m unittest discover -s tests -v
```

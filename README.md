# conso-beep

Soft chimes that tell you what your coding agents need.
They fit the sound of your room.

| You hear | It means |
| --- | --- |
| `permission` | An agent needs a yes |
| `question` | An agent has a question |
| `done` | A turn is finished |
| `fail` | A turn stopped on an error |
| `tool-fail` | One step failed |
| `auth` | You are signed in |

- **In tune:** with the mic on, it matches the key and volume of your music.
- **In place:** the sound comes from the side of the screen where the agent is. It is muffled if the agent is on another desktop.
- **Not pushy:** it waits 10 seconds first. Answer in time, and it stays quiet.

## Install

You need Python 3.10+.

```bash
pip install -e .
conso-beep --melody done --cooldown 0
```

X11 also needs `libXss.so.1` and `libXinerama.so.1`.

## Connect your agents

Set up [agent-events](https://github.com/jjjpanda/agent-events) first. It tells conso-beep when something happens.
Then add this to `~/.agents/agent-events.toml`, with the Python you installed into:

```toml
[conso-beep]
run = ["/path/to/python", "-S", "/path/to/conso-beep/conso_beep/__main__.py", "event"]
```

These chimes listen to the mic. To keep it off, add `"--root", "C5"` to the end of `run`.
Other flags, such as `--volume` and `--cooldown`, go there too.

## Privacy

- `--mic` keeps 30s of audio in memory only.
- macOS needs Screen Recording and Accessibility.
- Wayland `--wait-idle` needs the `input` group; key data is discarded.

## Make your own

Write notes as `semitones,vol,beats`, at 96 BPM:

```bash
conso-beep --root C5 -- 0,0.4,1/12 4,0.5,1/12 7,0.55,1/8
```

- `--auto-key` and `--mic` follow the music's tempo, from 72 to 128 BPM. Over speech, `--mic` uses the default root.
- `--pan` moves a sound left or right. Without it, your own sounds play in the center.
- `--wait-idle` waits up to 5 seconds for a pause in typing.
- `--session ID` lets a new beep, or `--clear`, cancel the one still waiting.

A small daemon on port `47392` plays the sounds and serves a dashboard.
Run `conso-beep --help` for every flag, or see [examples/usage.sh](examples/usage.sh).

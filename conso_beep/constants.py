from typing import NamedTuple

DAEMON_PORT = 47392
MAX_RECORD_SECONDS = 30.0
DEFAULT_GAIN = 0.25
DEFAULT_ROOT_HZ = 440.0
MAX_ROOT_HZ = 840.0
MAX_TICKS = 3


class Partial(NamedTuple):
    ratio: float
    weight: float
    decay_s: float


class Timbre(NamedTuple):
    partials: tuple[Partial, ...]
    attack_s: float
    ring_s: float


TIMBRES: dict[str, Timbre] = {
    "sine": Timbre(
        partials=(Partial(1, 1.0, 0.15), Partial(2, 0.05, 0.035)),
        attack_s=0.005,
        ring_s=0.34,
    ),
    "marimba": Timbre(
        partials=(Partial(1, 1.0, 0.075), Partial(2, 0.06, 0.022), Partial(4, 0.22, 0.012)),
        attack_s=0.002,
        ring_s=0.22,
    ),
}
TONES = tuple(TIMBRES)

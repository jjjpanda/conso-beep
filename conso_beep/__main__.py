import sys

if not __package__:
    from pathlib import Path

    sys.path[0] = str(Path(__file__).resolve().parent.parent)

if sys.argv[1:2] == ["event"]:
    from conso_beep.event import main as event_main

    sys.exit(event_main(sys.argv[2:]))

from conso_beep.beep import main

sys.exit(main())

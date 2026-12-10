import sys

if not __package__:
    from pathlib import Path

    sys.path[0] = str(Path(__file__).resolve().parent.parent)

from conso_beep.beep import main

sys.exit(main())

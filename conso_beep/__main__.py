import sys

if not __package__:
    from pathlib import Path

    sys.path[0] = str(Path(__file__).resolve().parent.parent)

if sys.argv[1:2] == ["hook"]:
    from conso_beep.hooks import main as hook_main

    sys.exit(hook_main(sys.argv[2:]))

from conso_beep.beep import main

sys.exit(main())

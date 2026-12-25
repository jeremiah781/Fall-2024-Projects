"""What the app runs when it is opened: the same window as ``python -m drone_jammer``."""
import sys

from drone_jammer.__main__ import main

if __name__ == "__main__":
    # The window makes a GIF by starting "python -m drone_jammer ..." once more.  Inside
    # the app, "python" is the app itself, which has no use for those first two words.
    arguments = sys.argv[1:]
    if arguments[:2] == ["-m", "drone_jammer"]:
        del arguments[:2]
    main(arguments)

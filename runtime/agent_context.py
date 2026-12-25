"""Glow Up carries what you tell a coding agent from one session to the next, and keeps your private notes on your computer."""

import sys
from pathlib import Path

VERSION = "0.4.0"


def main() -> int:
    words = sys.argv[1:]
    settings = Path.home() / '.config/agent-context/settings.json'
    # The installed command names its settings, and one that a session got from an earlier release names them again.
    while words[:1] == ['--settings'] and len(words) > 1:
        settings, words = Path(words[1]).expanduser(), words[2:]
    # A client waits for its hook on every tool call, so a hook loads none of the commands.
    if words[:1] == ['hook']:
        import hooks
        return hooks.main(settings, words[1:])
    import commands
    return commands.main(settings, words)


if __name__ == '__main__':
    raise SystemExit(main())

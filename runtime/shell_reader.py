"""Read a command as bash and zsh both would, or say that it cannot be read for certain."""

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple, NoReturn

NAME = "[A-Za-z_][A-Za-z0-9_]*"
# A run of characters that stand for themselves wherever they are in a word.
ORDINARY = re.compile(r"[^\s'\"\\$`&|;<>(){}*?\[\]^#~=\x00-\x1f\x7f]+")
IN_DOUBLE_QUOTES = re.compile(r'[^"\\$`]+')
# `${NAME...}` may hold an operator, but no quote, no second expansion and no `=`, which sets the variable.
VARIABLE = re.compile(rf"\$(?:{NAME}|[0-9?$!#@*_-]|\{{#?{NAME}[^{{}}()'\"\\$`=&|;<>\n]*\}})")
SETTING = re.compile(rf"({NAME})\+?=")
WORD_ENDS = r"(?=[ \t\n;&|<>)]|\Z)"
# Where a `$` stands for itself, in double quotes and outside them.
QUOTED_DOLLAR = re.compile(r'\$(?=[\s"|)/,.%;&<>\]}\\])')
PLAIN_DOLLAR = re.compile(rf"\${WORD_ENDS}")
HEREDOC = re.compile(rf"<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2{WORD_ENDS}")
# The way to give a program a text of several lines as one word: "$(cat <<'EOF' ... EOF )".
TEXT_OF_LINES = re.compile(r"\$\([ \t]*cat[ \t]+<<[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1[ \t]*\n")
# zsh takes a `!` or `|` after some of these as part of the sign, and bash takes it as a file's name.
REDIRECT = re.compile(r"(?:&>>|&>|>>|>\||>&|<&|<>|>|<)(?![&|<>!])")
ANOTHER_OUTPUT = re.compile(rf"(?:[0-9]+|-){WORD_ENDS}")
JOINS = re.compile(r"&&|\|\||\|&|[&|;](?![&|;!])")
# A line that goes on in the next one, where no word or sign can be cut in two by it.
CONTINUED = re.compile(r"(?<![^ \t\n])\\\n")
# A shell reads a command after one of these, and may run it several times or not at all.
LEADS = {"!", "{", "if", "then", "else", "elif", "while", "until", "do", "time"}
LOOPS = {"for", "while", "until"}
# A pipe or a redirect after one of these takes what every command since the word that opened it prints.
CLOSES = {"}", "fi", "done"}
CHANGES_FOLDER = {"cd", "chdir", "pushd", "popd"}
# These make, move and remove no folder that a later `cd` may go to, and neither does `sed -n`.
MOVES_NOTHING = {"[", "cat", "cut", "date", "echo", "egrep", "fgrep", "grep", "head", "ls", "printf", "pwd", "rg", "sort", "tail", "test", "tr", "true", "uniq", "wc"}
# A path that is not absolute stands for a folder only the shell can know.
UNKNOWN_FOLDER = Path()


class Command(NamedTuple):
    """One program and its words, as the program gets them. None is a word only the shell can know."""
    words: list[str | None]
    written: list[str]  # The same words as they stand in the text.
    joined: str  # What stands before it: "&&", "||", "|", "&", or ";", as a line break is too. Empty for the first.
    files: list[str | None]  # What its redirects read or write. A `<<<` text only the shell can know adds None too.
    sets: list[tuple[str, str | None]]  # The variables it sets before the program's name.
    beside: list[str]  # What else it is given, as it stands in the text: the variables, and each file or text it reads as its input.
    inner: list[Script]  # The commands it has in parentheses. They run before it, in a shell of their own.


class Script(NamedTuple):
    commands: list[Command]
    in_words: list[str]  # The text of each "$(cat <<'EOF' ... )".


class Unreadable(Exception):
    pass


def unreadable() -> NoReturn:
    raise Unreadable


class Reader:
    def __init__(self, text: str, at: int = 0, *, inside: bool = False) -> None:
        self.text = text
        self.at = at
        self.inside = inside  # Reading what stands in parentheses, up to the one that closes them.
        self.commands: list[Command] = []
        self.in_words: list[str] = []
        self.waiting: list[tuple[str, bool, bool, list[str]]] = []
        self.joined = ""
        self.start_command()

    def start_command(self) -> None:
        self.words: list[str | None] = []
        self.written: list[str] = []
        self.files: list[str | None] = []
        self.sets: list[tuple[str, str | None]] = []
        self.beside: list[str] = []
        self.inner: list[Script] = []
        self.grouped = False

    def next_is(self, characters: str) -> bool:
        return self.at < len(self.text) and self.text[self.at] in characters

    def lines_until(self, tag: str, *, quoted: bool, tabs: bool = False) -> str:
        """The lines before the one that holds `tag` alone."""
        start = self.at
        while self.at < len(self.text):
            end = self.text.find("\n", self.at)
            end = len(self.text) if end < 0 else end
            line = self.text[self.at:end]
            if (line.lstrip("\t") if tabs else line) == tag:
                lines = self.text[start:self.at]
                # With a plain tag the shell runs what `$( )` or backquotes hold, and a backslash joins two lines.
                if not quoted and re.search(r"[$`]|\\[\\\n]", lines):
                    unreadable()
                self.at = min(end + 1, len(self.text))
                return lines
            self.at = end + 1
        unreadable()

    def parentheses(self, opening: int) -> None:
        """Pass over a `( )` or a `$( )`, and keep the commands in it."""
        reader = Reader(self.text, self.at + opening, inside=True)
        # Two in a row hold arithmetic, and a pattern of a `case` ends in a parenthesis that closes none.
        if reader.next_is("("):
            unreadable()
        script = reader.script()
        if any("case" in command.words for command in script.commands):
            unreadable()
        # The lines of a heredoc begin after the first line break outside quotes, and shells differ on one in here.
        if self.waiting and "\n" in self.text[self.at:reader.at]:
            unreadable()
        self.inner.append(script)
        self.in_words += script.in_words
        self.at = reader.at + 1

    def in_double_quotes(self) -> str | None:
        self.at += 1
        parts: list[str] = []
        known = True
        while self.at < len(self.text):
            run = IN_DOUBLE_QUOTES.match(self.text, self.at)
            if run:
                parts.append(run.group())
                self.at = run.end()
            elif self.next_is('"'):
                self.at += 1
                return "".join(parts) if known else None
            elif self.next_is("\\"):
                escaped = self.text[self.at + 1:self.at + 2]
                if not escaped:
                    unreadable()
                if escaped != "\n":
                    parts.append(escaped if escaped in '"\\$`' else "\\" + escaped)
                self.at += 2
            elif lines := TEXT_OF_LINES.match(self.text, self.at):
                self.at = lines.end()
                self.in_words.append(self.lines_until(lines[2], quoted=bool(lines[1])))
                parts.append(self.in_words[-1].rstrip("\n"))
                closing = re.compile(r"[ \t\n]*\)").match(self.text, self.at)
                if not closing:
                    unreadable()
                self.at = closing.end()
            elif self.text.startswith("$(", self.at):
                known = False
                self.parentheses(2)
            elif variable := VARIABLE.match(self.text, self.at):
                known = False
                self.at = variable.end()
            elif QUOTED_DOLLAR.match(self.text, self.at):
                parts.append("$")
                self.at += 1
            else:
                unreadable()
        unreadable()

    def word(self, start: int) -> tuple[str | None, bool]:
        """The rest of the word that starts at `start`, and whether any of it stood in quotes."""
        parts: list[str] = []
        known, quoted = True, False
        while self.at < len(self.text):
            run = ORDINARY.match(self.text, self.at)
            character = self.text[self.at]
            if run:
                parts.append(run.group())
                self.at = run.end()
            elif character == "'":
                end = self.text.find("'", self.at + 1)
                if end < 0:
                    unreadable()
                parts.append(self.text[self.at + 1:end])
                quoted, self.at = True, end + 1
            elif character == '"':
                inside = self.in_double_quotes()
                known = known and inside is not None
                parts.append(inside or "")
                quoted = True
            elif character == "\\":
                escaped = self.text[self.at + 1:self.at + 2]
                if escaped in ("", "\n"):
                    unreadable()
                parts.append(escaped)
                quoted, self.at = True, self.at + 2
            elif self.text.startswith("$(", self.at):
                known = False
                self.parentheses(2)
            elif variable := VARIABLE.match(self.text, self.at):
                known, self.at = False, variable.end()
            elif PLAIN_DOLLAR.match(self.text, self.at):
                parts.append("$")
                self.at += 1
            elif character in "*?[]{}^#" and (character != "#" or self.at > start):
                known, self.at = False, self.at + 1
            elif character == "~" and self.at == start and re.compile(rf"~(?=/)|~{WORD_ENDS}").match(self.text, start):
                parts.append(str(Path.home()))
                self.at += 1
            elif character in "~=" and self.at > start:
                # After one of these a shell may put the home folder in place of a `~`, and zsh a program's path for a `=`.
                known = known and self.text[self.at - 1] not in "=:"
                parts.append(character)
                self.at += 1
            elif character in "~=":
                known, self.at = False, self.at + 1
            else:
                break
        if self.waiting and "\n" in self.text[start:self.at]:
            unreadable()
        if self.text[start:self.at] in ("{", "}", "[", "]", "[[", "]]"):
            return self.text[start:self.at], False
        value = "".join(parts)
        # In quotes a `~` is a letter like any other, but whoever reads the word as a path would take it for the home folder.
        return (value if known and not value.startswith("~") else None), quoted

    def redirect(self) -> None:
        in_place = self.text.startswith("<<<", self.at)
        if in_place:
            self.at += 3
        elif self.text.startswith("<<", self.at):
            opening = HEREDOC.match(self.text, self.at)
            if not opening or self.inside:
                unreadable()
            self.waiting.append((opening[3], bool(opening[2]), bool(opening[1]), self.beside))
            self.at = opening.end()
            return
        else:
            sign = REDIRECT.match(self.text, self.at)
            if not sign:
                unreadable()
            self.at = sign.end()
            another = ANOTHER_OUTPUT.match(self.text, self.at) if sign.group() in (">&", "<&") else None
            if another:
                self.at = another.end()
                return
        while self.next_is(" \t"):
            self.at += 1
        start = self.at
        value, _ = self.word(start)
        if self.at == start:
            unreadable()
        if in_place or sign.group() in ("<", "<>"):
            self.beside.append(self.text[start:self.at])
        if not in_place or value is None:
            self.files.append(value)

    def next_word(self) -> None:
        start = self.at
        setting = None if self.words else SETTING.match(self.text, self.at)
        if setting:
            self.at = setting.end()
            self.sets.append((setting[1], self.word(start)[0]))
            self.beside.append(self.text[start:self.at])
            return
        value, quoted = self.word(start)
        # In zsh a `}` ends a group wherever it stands alone, and bash hands it to the program.
        if self.at == start or self.grouped or (self.words and self.text[start:self.at] == "}"):
            unreadable()
        # A digit written against a redirect says which output it moves. Shells differ on a longer number.
        if value and not quoted and self.next_is("<>") and re.fullmatch("[0-9]+", value):
            if len(value) > 1:
                unreadable()
            return
        self.words.append(value)
        self.written.append(self.text[start:self.at])

    def end_command(self, joined: str) -> None:
        if self.words or self.files or self.sets or self.inner:
            self.commands.append(Command(self.words, self.written, self.joined, self.files, self.sets, self.beside, self.inner))
            self.joined = joined
            self.start_command()
        elif joined != "\n":
            unreadable()
        # A line break with no command before it leaves the next one joined as it was.

    def script(self) -> Script:
        while self.at < len(self.text) and not (self.inside and self.next_is(")")):
            if self.next_is(" \t"):
                self.at += 1
            elif CONTINUED.match(self.text, self.at):
                self.at += 2
            elif self.next_is("\n"):
                self.end_command("\n")
                self.at += 1
                for tag, quoted, tabs, beside in self.waiting:
                    beside.append("\n" + self.lines_until(tag, quoted=quoted, tabs=tabs))
                self.waiting = []
            elif self.next_is("#"):
                if self.inside:
                    unreadable()
                end = self.text.find("\n", self.at)
                self.at = len(self.text) if end < 0 else end
            elif self.next_is("<>") or self.text.startswith("&>", self.at):
                self.redirect()
            elif self.next_is("&|;"):
                sign = JOINS.match(self.text, self.at)
                if not sign:
                    unreadable()
                self.end_command("|" if sign.group() == "|&" else sign.group())
                self.at = sign.end()
            elif self.next_is("(") and not (self.words or self.files or self.sets or self.inner):
                self.parentheses(1)
                self.grouped = True
            else:
                self.next_word()
        if self.waiting or (self.inside and self.at >= len(self.text)):
            unreadable()
        self.end_command("\n")
        return Script([command._replace(joined=";") if command.joined == "\n" else command for command in self.commands],
                      self.in_words)


def read_script(text: str) -> Script | None:
    """The commands of a text in order, or None when what a shell would make of it is not certain."""
    try:
        return Reader(text).script()
    except Unreadable:
        return None


def beside(value: str, folder: Path) -> Path:
    """The path a name stands for when Git or a shell reads it in `folder`."""
    path = Path(os.path.expanduser(value))
    return path if path.is_absolute() else folder / path


def came_by(folder: Path) -> Path:
    """The path a shell has for the folder it starts in, which can go through a link."""
    named = Path(os.environ.get("PWD", ""))
    # Asked of the disk, UNKNOWN_FOLDER is the folder this process runs in.
    there = named.is_absolute() and folder.is_absolute() and named.is_dir() and folder.is_dir()
    return named if there and named.samefile(folder) else folder


def entered(words: list[str | None], folder: Path) -> Path:
    """The folder a `cd` goes to, when it names one that is there."""
    name = "~" if words == ["cd"] else words[1] if len(words) == 2 and words[0] == "cd" else None
    # The shell looks for a bare name under CDPATH first.
    if not name or name.startswith(("-", "+")) or (os.environ.get("CDPATH") and not name.startswith(("/", "./", "../"))):
        return UNKNOWN_FOLDER
    target = beside(name, came_by(folder))
    # For a `..` a shell goes back along the path it came by. A link on that path makes it another folder than the disk's.
    along = Path(os.path.normpath(target))
    known = target.is_absolute() and target.is_dir() and os.access(target, os.X_OK) and along.is_dir() and along.samefile(target)
    return along if known else UNKNOWN_FOLDER


class Placed(NamedTuple):
    """A command as a shell comes to it."""
    command: Command
    words: list[str | None]  # Its words from the program's name on, without an `if`, a `do` or the like before it.
    written: list[str]
    folder: Path  # Where it runs, or UNKNOWN_FOLDER.
    branched: bool  # A loop or a condition may run it several times or not at all.
    piped: bool
    passes: bool  # What it prints may go to another command or to a file.


def leads(command: Command) -> int:
    """How many words, such as an `if` or a `do`, stand before the program's name."""
    return next((at for at, word in enumerate(command.words) if word not in LEADS), len(command.words))


def program(command: Command) -> str | None:
    """The program's name, or None when it has none or only the shell can know it."""
    return next((word for word in command.words if word not in LEADS), None)


def passes_on(command: Command, following: list[Command]) -> bool:
    return any(name != os.devnull for name in command.files) or any(after.joined == "|" for after in following)


class Walk:
    """Goes through a script as a shell does, and knows the folder each command runs in."""

    def __init__(self) -> None:
        self.ran = False  # A command that ran before a `cd` may have changed what the `cd` finds.
        self.branched = False
        self.redirected = False  # An `exec` given only a redirect moved what every command after it prints.

    def follow(self, script: Script, folder: Path, *, inside: bool = False) -> Iterator[Placed]:
        commands = script.commands
        began = folder
        left = False  # A `cd` before this may have failed, and only `&&` keeps what follows from running then.
        last_move = max((at for at, command in enumerate(commands) if program(command) in CHANGES_FOLDER), default=0)
        last_close = max((at for at, command in enumerate(commands) if program(command) in CLOSES and passes_on(command, commands[at + 1:at + 2])), default=0)
        for position, command in enumerate(commands):
            before = leads(command)
            words, written, following = command.words[before:], command.written[before:], commands[position + 1:position + 2]
            # Before a `&` bash runs the whole list in a copy of the shell, where a `cd` ends with it. zsh runs only the last part so.
            # In a loop, a `cd` further on comes before this command in the next round.
            if ((left and command.joined not in ("&&", "|")) or (command.joined == "&" and folder != began)
                    or (position < last_move and not LOOPS.isdisjoint(command.words[:before + 1]))):
                folder, left = UNKNOWN_FOLDER, False
            if command.joined not in ("&&", "||", "|"):
                began = folder
            for inner in command.inner:
                yield from self.follow(inner, folder, inside=True)
            if before:
                self.branched = True
            yield Placed(command, words, written, folder, self.branched, command.joined == "|",
                         inside or self.redirected or position < last_close or passes_on(command, following))
            if words and words[0] in CHANGES_FOLDER:
                apart = self.branched or command.joined in ("|", "||") or any(after.joined == "|" for after in following)
                folder = UNKNOWN_FOLDER if apart else entered(words, folder)
                left = self.ran
            elif words:
                self.ran = self.ran or (words[0] not in MOVES_NOTHING and words[:2] != ["sed", "-n"])
                self.branched = self.branched or words[0] == "for"
                self.redirected = self.redirected or (words[-1] == "exec" and passes_on(command, []))


def in_order(script: Script | None, folder: Path) -> list[Placed]:
    """Every command of a script that starts in `folder`, the ones in parentheses included. None of a script that cannot be read."""
    return list(Walk().follow(script, folder)) if script else []

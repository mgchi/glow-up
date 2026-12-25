"""Reads a script as a shell does: the words of each command, what flows into it, and the folder it runs in.

It runs nothing and never fails. What no shell would take is read as far as it goes.
"""

import os
import re
from bisect import bisect_left
from collections.abc import Iterable
from itertools import islice, product

# A variable in the value of a word, so that a `$` in single quotes stays one. What a command prints has no name.
MARK, UNKNOWN = re.compile('\ue000(\\w*)\ue001'), '\ue000\ue001'
PLAIN, IN_QUOTES, PATTERN = re.compile(r'[^\s\'"\\$`&|;<>()]+'), re.compile(r'[^"\\$`]+'), re.compile(r'[*?\[{]')
VARIABLE = re.compile(r'\$(?:(\w+)|[@*#?!$-]|\{[#!]?(\w+)(?:[^{}$`"\'\\]*\})?)')
BACKQUOTES, ESCAPED = re.compile(r'`((?:[^`\\]|\\.)*+)`?', re.DOTALL), re.compile(r"\$'((?:[^'\\]|\\.)*+)'?", re.DOTALL)
# Blanks, comments, and the end of a line that goes on in the next one.
GAP = re.compile(r'(?:[^\S\n]|\\\n|#[^\n]*)*+')
SIGN = re.compile(r'\n|;[;&|]*|&&|&(?!>)|\|[|&]?|[()]')
REDIRECT = re.compile(r'\d*(<<<|<<-?|[<>]&|>\||<>|&?>>?(?!\()|<(?!\())')
OTHER_OUTPUT = re.compile(r'[^\S\n]*(?:\d+-?|-)')
TAG = re.compile(r'[^\S\n]*(?:\'([^\'\n]*)\'|"([^"\n]*)"|(\\?)([^\s\'"\\;&|<>()]+))')
BRACES = re.compile(r'\{([^{}]*)\}')
SETS = re.compile(r'(\w+)(?:\[[^\]\s]*\])?\+?=')
FUNCTION = re.compile(r'(?:function[^\S\n]+[\w:.-]+(?:[^\S\n]*\([^\S\n]*\))?|[\w:.-]+[^\S\n]*\([^\S\n]*\))\s*')
# The words that open a group of commands, each with the one that closes it, and the words that stand before a command.
OPENS = {'{': '}', 'if': 'fi', 'case': 'esac', **dict.fromkeys(('for', 'select', 'while', 'until'), 'done')}
LEADS = {'then', 'do', 'else', 'elif', '!', 'coproc'}
SHELLS = {'bash', 'dash', 'ksh', 'sh', 'zsh'}
# These run the program that comes after them, some of them behind a word such as `run`.
RUNNERS = set('builtin bunx caffeinate command doas doppler dotenv env exec gtimeout hatch infisical mise nice noglob nohup npm npx op parallel pdm pipx '
              'pnpm poetry setsid stdbuf sudo time timeout uv uvx watch xargs yarn'.split())
VERBS = {'run', 'exec', 'dlx', 'x', 'tool'}
DECLARES = {'declare', 'export', 'local', 'readonly', 'typeset'}
# How deep one command may stand in another, how often a script may hold another one, and how many folders or values are followed.
DEEPEST, SCRIPTS, MOST = 40, 5, 8


# Written out, because a tool call waits for this, and `dataclasses` takes longer to load than all the rest.
class Word:
    __slots__ = ('value', 'pattern', 'inner')

    def __init__(self, value: str = '', pattern: bool = False, inner: Iterable['Command'] = ()) -> None:
        self.value = value  # Without its quotes.
        self.pattern = pattern  # Whether the shell may put other words in its place, as for `*.md`.
        self.inner = [*inner]  # The commands in it, whose output it takes.


class Command:
    __slots__ = ('joined', 'lead', 'words', 'sets', 'reads', 'writes', 'given', 'kind', 'group', 'main', 'program', 'before', 'open', 'folders', 'unsure', 'source', 'parent')

    def __init__(self, words: Iterable[Word] = (), source: 'Command | None' = None) -> None:
        self.joined, self.lead = ';', ''  # The sign before it, and words such as `else`.
        self.words = [*words]  # Once `Shell` has seen it, only the ones after its program.
        self.sets: list[tuple[str, Word]] = []
        self.reads: list[Word] = []  # The files after a `<`,
        self.writes: list[Word] = []  # and after a `>`.
        self.given: list[Word] = []  # The lines of a heredoc, or the text after `<<<`.
        self.kind = ''  # What opens a group: `(`, `{`, or a word such as `if`.
        self.group: list[Command] = []
        # The rest is what `Shell` finds out.
        self.main: Word | None = None  # The word that names its program.
        self.program = ''
        self.before: list[Word] = []  # As in `sudo -u www`.
        self.open = source is not None  # Whether it takes more words than the script shows, as after `xargs`.
        self.folders: list[str] = []  # Where it may run.
        self.unsure = False  # Whether a `cd` before it goes to a folder that only the shell knows.
        self.source = source  # The command whose output it reads,
        self.parent: Command | None = None  # and the group it stands in, whose input it reads otherwise.

    def holds(self) -> bool:
        return bool(self.words or self.sets or self.reads or self.writes or self.kind)


class Reader:
    def __init__(self, text: str, depth: int = 0) -> None:
        self.text, self.at, self.depth = text, 0, depth
        self.waiting: list[tuple[Command, str, bool]] = []  # The heredocs whose lines are still to come.
        self.ends: dict[str, list[int]] | None = None

    def commands(self, closing: str = '') -> list[Command]:
        """The commands up to the `)`, or the word such as `fi`, that closes them. It is taken along."""
        text, found, command = self.text, [], Command()
        while (at := GAP.match(text, self.at).end()) < len(text):
            self.at = at
            if sign := REDIRECT.match(text, at):
                self.at = sign.end()
                self.redirect(command, sign[1])
                continue
            sign = sign[0] if (sign := SIGN.match(text, at)) else ''
            if command.kind and sign in ('', '('):
                # A word after a group begins the next command, as after the pattern of a `case`.
                found.append(command)
                command = Command()
            if sign == '(':
                self.at += 1
                if self.depth < DEEPEST and command.words:
                    command.words[-1].inner += self.deeper(')')
                elif self.depth < DEEPEST:
                    command.kind, command.group = '(', self.deeper(')')
            elif sign:
                self.at += len(sign)
                if command.holds():
                    found.append(command)
                    command = Command()
                if sign == '\n':
                    # A line that ends in `&&` goes on in the next one.
                    self.heredocs()
                else:
                    command.joined = '|' if sign == '|&' else sign if sign in ('&&', '||', '|', '&') else ';;' if sign[1:] else ';'
                if sign == closing:
                    return found
            else:
                first = not (command.words or command.sets)
                if first and (name := FUNCTION.match(text, at)):
                    self.at = name.end()
                    command.lead += '()'
                    continue
                name, word = None if command.words else SETS.match(text, at), self.word()
                bare = word.value if first and text[at:self.at] == word.value else ''
                if self.at == at:
                    self.at += 1
                elif name:
                    command.sets.append((name[1], Word(word.value[len(name[0]):], word.pattern, word.inner)))
                elif bare and bare == closing:
                    break
                elif bare in OPENS and self.depth < DEEPEST:
                    command.kind, command.group = bare, self.deeper(OPENS[bare])
                elif bare in LEADS:
                    command.lead += bare
                else:
                    command.words.append(word)
        else:
            self.at = len(text)
        return [*found, command] if command.holds() else found

    def deeper(self, closing: str) -> list[Command]:
        self.depth += 1
        found = self.commands(closing)
        self.depth -= 1
        return found

    def redirect(self, command: Command, sign: str) -> None:
        if sign in ('<<', '<<-'):
            if tag := TAG.match(self.text, self.at):
                self.at = tag.end()
                self.waiting.append((command, (tag[1] or tag[2] or tag[4] or '').strip(), not tag[4] or bool(tag[3])))
        elif sign in ('<&', '>&') and (other := OTHER_OUTPUT.match(self.text, self.at)):
            self.at = other.end()
        else:
            self.at = GAP.match(self.text, self.at).end()
            (command.given if sign == '<<<' else command.reads if sign[0] == '<' else command.writes).append(self.word())

    def heredocs(self) -> None:
        """Take the lines of each heredoc that waits for them. One without its last line is none."""
        if self.waiting and self.ends is None:
            self.ends, at = {}, 0
            for line in self.text.split('\n'):
                # In bash a heredoc in `$( )` can end in `EOF)`.
                self.ends.setdefault(line.strip().split(')')[0], []).append(at)
                at += len(line) + 1
        for command, tag, literal in self.waiting:
            places = self.ends.get(tag, [])
            if (place := bisect_left(places, self.at)) < len(places):
                lines, word = self.text[self.at:places[place]], Word()
                word.value = lines if literal else Reader(lines, self.depth + 1).quoted(word)
                command.given.append(word)
                self.at = self.text.index(tag, places[place]) + len(tag)
        self.waiting = []

    def word(self) -> Word:
        text, parts, word = self.text, [], Word()
        while self.at < len(text):
            sign = text[self.at]
            if run := PLAIN.match(text, self.at):
                parts.append(run[0])
                word.pattern = word.pattern or bool(PATTERN.search(run[0]))
                self.at = run.end()
            elif sign == "'":
                end = text.find("'", self.at + 1)
                end = len(text) if end < 0 else end
                parts.append(text[self.at + 1:end])
                self.at = end + 1
            elif sign == '"' or text.startswith('$"', self.at):
                self.at += len(sign) + (sign == '$')
                parts.append(self.quoted(word, '"'))
            elif sign == '\\':
                parts.append(text[self.at + 1:self.at + 2].replace('\n', ''))
                self.at += 2
            elif found := ESCAPED.match(text, self.at):
                parts.append(re.sub(r'\\(.)', lambda match: {'n': '\n', 't': '\t'}.get(match[1], match[1]), found[1], flags=re.DOTALL))
                self.at = found.end()
            elif sign in '$`':
                parts.append(self.expansion(word))
            elif self.depth < DEEPEST and (sign == '(' and parts or text[self.at:self.at + 2] in ('<(', '>(')):
                # As in `files=(a b)` and `<(ls)`.
                self.at += 1 + (sign != '(')
                word.inner += self.deeper(')')
                parts.append('()' if sign == '(' else UNKNOWN)
            else:
                break
        word.value = ''.join(parts)
        return word

    def quoted(self, word: Word, closing: str = '') -> str:
        """What stands in double quotes or in a heredoc, where only a `$`, a backquote and a backslash mean more."""
        text, parts = self.text, []
        while self.at < len(text):
            sign = text[self.at]
            if run := IN_QUOTES.match(text, self.at):
                parts.append(run[0])
                self.at = run.end()
            elif sign == '\\':
                after = text[self.at + 1:self.at + 2]
                parts.append('' if after == '\n' else after if after in '"\\$`' else sign + after)
                self.at += 2
            elif sign == '"':
                self.at += 1
                if closing:
                    break
                parts.append(sign)
            else:
                parts.append(self.expansion(word))
        return ''.join(parts)

    def expansion(self, word: Word) -> str:
        """A variable, or commands in `$( )` or backquotes."""
        text = self.text
        if found := BACKQUOTES.match(text, self.at):
            self.at = found.end()
            if self.depth < DEEPEST:
                word.inner += Reader(re.sub(r'\\([\\`$])', r'\1', found[1]), self.depth + 1).commands()
            return UNKNOWN
        if text.startswith('$(', self.at) and self.depth < DEEPEST:
            self.at += 2
            word.inner += self.deeper(')')
            return UNKNOWN
        if found := VARIABLE.match(text, self.at):
            self.at = found.end()
            return f'\ue000{found[1] or found[2] or ""}\ue001'
        self.at += 1
        return '$'


def merged(*lists: list[str]) -> list[str]:
    return list(dict.fromkeys(name for names in lists for name in names))[:MOST]


def spread(value: str) -> list[str]:
    """The words that the braces of one stand for, as in `{a,b}.md`."""
    todo, found = [value], []
    while todo and len(todo) + len(found) < 50:
        word = todo.pop()
        if braces := next((match for match in BRACES.finditer(word) if ',' in match[1]), None):
            todo += [word[:braces.start()] + part + word[braces.end():] for part in reversed(braces[1].split(','))]
        else:
            found.append(word)
    return found + todo


def located(value: str, folder: str) -> str:
    """The path that a word stands for in a folder."""
    return os.path.normpath(os.path.join(folder, os.path.expanduser(value)))


class Shell:
    """Goes through a script, and notes for each command its program, its folders and what flows into it."""

    def __init__(self, script: str, folder: str, known: re.Pattern[str]) -> None:
        self.known = known  # The programs to look for behind one of the RUNNERS.
        self.runs: list[Command] = []  # Every command, each one after the commands inside its words.
        self.values: dict[str, list[Word]] = {}  # All that the script gives each variable.
        self.known_values: dict[tuple[str, str, int], list[str]] = {}  # What those stand for, until the script sets another one.
        self.asked: set[str] = set()
        self.wrote: dict[str, list[Command]] = {}  # The commands that write each file.
        self.been: list[str] = [folder]
        self.unsure, self.scripts = False, 0
        self.room, self.turns = 200_000 + len(script), 20  # How many characters of scripts it still reads, and how often it goes through a loop again.
        self.walk(Reader(script).commands(), [folder])

    def walk(self, commands: list[Command], start: list[str], parent: Command | None = None) -> list[str]:
        """Go through commands that start in one of some folders, and say in which ones the shell may be after them."""
        good, bad, kept = start, [], []  # The folders after a command that worked, after one that did not, and after other branches.
        before, began, piped, otherwise = None, start, start, []
        for command in commands:
            sign = command.joined
            if sign == ';;':
                kept, here = merged(kept, bad, good), start
            elif 'then' in command.lead:
                # A condition may move the shell too, and fail after that.
                here, otherwise = good, bad
            elif 'do' in command.lead:
                here = otherwise = merged(bad, good)
            elif 'el' in command.lead:
                kept, here, otherwise = merged(kept, bad, good), otherwise, []
            elif sign == '&':
                # What stood before it ran in a shell of its own.
                here = merged(began, bad, good)
            else:
                here = piped if sign == '|' else good if sign == '&&' else bad if sign == '||' else merged(bad, good)
            if sign not in ('&&', '||', '|'):
                began = here
            if sign == '|':
                command.source = before
            else:
                piped = here
            command.parent = parent
            worked, failed = self.run(command, here or start)[::-1 if '!' in command.lead else 1]
            # A `cd` in a pipe moves some shells and not others.
            good = merged(good, worked, piped) if sign == '|' else merged(good, worked) if sign == '||' else worked
            bad = merged(bad, failed) if sign in ('&&', '|') else failed
            before = command
        return merged(kept, bad, good, otherwise)

    def run(self, command: Command, here: list[str]) -> tuple[list[str], list[str]]:
        """Note a command and all that runs inside it, and say where the shell is when it worked and when it did not."""
        # In the next turn of a loop it is the same command, maybe in another folder.
        first = not command.folders
        command.folders, command.unsure = merged(command.folders, here), command.unsure or self.unsure
        for name, word in command.sets if first else ():
            self.give(name, word)
        for word in (*(word for _, word in command.sets), *command.words, *command.reads, *command.given, *command.writes):
            if word.inner:
                self.walk(word.inner, here)
        if first:
            self.settle(command)
            self.runs.append(command)
            if self.scripts < SCRIPTS and not command.kind:
                command.group = self.inside(command)
        program, words = command.program, command.words
        plain = [word for word in words if word.value[:1] != '-']
        if program == 'tee' and first:
            command.writes, command.words = [*command.writes, *plain], []
        for word in command.writes:
            self.note(word, command)
        if program in ('cp', 'mv') and len(plain) > 1:
            self.note(plain[-1], command)
        elif program in DECLARES:
            for word in words:
                if sets := SETS.match(word.value):
                    self.give(sets[1], Word(word.value[sets.end():], word.pattern, word.inner))
        elif program in ('cd', 'chdir', 'pushd', 'popd'):
            return self.moved(command, here, first)
        elif program in ('exit', 'return'):
            return [], []
        elif command.kind:
            if first and command.kind in ('for', 'select') and command.group and len(loop := command.group[0].words) > 2:
                self.give(loop[0].value, *loop[2:])
            after = self.walk(command.group, here, command)
            while OPENS.get(command.kind) == 'done' and self.turns and len(here) < MOST and set(after) - set(here):
                # The next turn starts where this one ended.
                self.turns -= 1
                here = merged(here, after)
                after = self.walk(command.group, here, command)
            # A function may be called later, or never.
            after = here if command.kind == '(' else after if command.kind == '{' and '()' not in command.lead else merged(here, after)
            return after, after
        elif command.group:
            self.scripts += 1
            after = self.walk(command.group, here, command)
            self.scripts -= 1
            if program == 'eval':
                return after, after
        return here, here

    def settle(self, command: Command) -> None:
        """Find the program of a command, past the likes of `sudo -u www` and `npx`."""
        at, runner, option = 0, '', False
        words = [one for word in command.words for one in ([Word(value, True, word.inner) for value in spread(word.value)] if word.pattern else [word])]
        while at < len(words):
            value = self.expand(words[at])[0]
            # As in `/usr/bin/git`, zsh's `=git` and `wrangler@latest`.
            name = re.sub('(?<=.)@.*', '', value.rsplit('/', 1)[-1]).removeprefix('=')
            if runner and value[:1] == '-':
                if runner == 'command' and value in ('-v', '-V'):
                    at = len(words)
                    break
                option = value != '--'
            elif name in RUNNERS:
                runner, option = name, False
                command.open = command.open or name in ('parallel', 'xargs')
            elif not runner or self.known.fullmatch(name) or ' ' in value:
                break
            elif option or value in VERBS or '=' in value or re.fullmatch(r'[\d.]+[smhd]?', value):
                option = False
            else:
                break
            at += 1
        command.before, command.main, command.words = words[:at], words[at] if at < len(words) else None, words[at + 1:]
        # `watch` and `parallel` take a whole script as one word.
        command.program = '' if command.main is None else 'eval' if runner and ' ' in value else name
        if command.program == 'eval' and runner:
            command.words = [command.main]

    def written(self, command: Command, name: Word | None) -> list[str]:
        """What the script wrote to a file before, as in `cat > a.py <<EOF`."""
        if not self.wrote or name is None:
            return []
        return [text for folder in command.folders for writer in self.wrote.get(located(name.value, folder), ()) for text in self.fed(writer)]

    def fed(self, command: Command) -> list[str]:
        """The text that the script itself puts into a command, as in `cat <<EOF | sh` and `echo ls > a.sh`."""
        texts = []
        for one in (command, command.source) if command.source else (command,):
            texts += [word.value for word in one.given]
            if one.program in ('echo', 'printf'):
                texts.append(' '.join(word.value for word in one.words))
        return texts

    def inside(self, command: Command) -> list[Command]:
        """The commands that one is given to run, as by `find -exec` and `bash -c`."""
        if command.program == 'find':
            at = next((at for at, word in enumerate(command.words, 1) if re.fullmatch('-(?:exec|ok)(?:dir)?', word.value)), 0)
            return [Command(command.words[at:], command)] if at else []
        found = []
        for script in self.scripts_of(command):
            self.room -= len(script)
            found += Reader(script).commands() if self.room > 0 else []
        return found

    def scripts_of(self, command: Command) -> list[str]:
        """The scripts that a command gives to a shell."""
        words = command.words
        if command.program == 'eval':
            return self.filled(words)
        if command.program not in SHELLS:
            return self.written(command, command.main) if command.program.endswith('.sh') else []
        for option, word in zip(words, words[1:]):
            if re.fullmatch(r'-\w*c', option.value):
                return self.filled([word])
        return [*self.fed(command), *self.written(command, next((word for word in words if word.value[:1] != '-'), None))]

    def filled(self, words: list[Word]) -> list[str]:
        """A script with the values of its variables, as in `eval "$COMMAND"`. Where they have several, each word of it can look them up."""
        values = [self.expand(word) for word in words]
        text, bare = ' '.join(value[0] for value in values), ' '.join(word.value for word in words)
        return [bare] if len(text) > 50_000 else [text, bare] if any(len(value) > 1 for value in values) else [text]

    def moved(self, command: Command, here: list[str], first: bool) -> tuple[list[str], list[str]]:
        words = [word for word in command.words if word.value == '-' or word.value[:1] != '-']
        word = words[0] if words else Word('~' if command.program == 'cd' else '-')
        values = {folder: self.expand(word, folder) for folder in here}
        if '-' in values[here[0]]:
            return merged(self.been, here), here
        if any(MARK.search(value) for value in values[here[0]]):
            self.unsure = True
            return here, here
        self.been = merged(here, self.been)
        places = {folder: [located(value, folder) for value in values[folder]] for folder in here}
        there = {place: os.path.isdir(place) for found in places.values() for place in found}
        # The script may make the folder first. To think so in every turn of a loop would lead too far.
        return merged([place for place in there if first or there[place]]), [folder for folder in here if not all(there[place] for place in places[folder])]

    def give(self, name: str, *words: Word) -> None:
        """Note what a variable may stand for. Any of them counts, so the first ones have to do for a script of thousands."""
        for word in words:
            # An array stands for each of its words.
            items = [item for one in word.inner for item in (*one.before, one.main, *one.words) if item] if word.value == '()' else [word]
            self.values[name] = [*self.values.get(name, ()), *items][:50]
        self.known_values.clear()

    def note(self, word: Word, command: Command) -> None:
        for folder in command.folders:
            for value in self.expand(word, folder):
                self.wrote[path] = [*self.wrote.get(path := located(value, folder), ()), command][:50]

    def expand(self, word: Word, folder: str = '', depth: int = 0) -> list[str]:
        """The values a word can have with those of its variables in it. One that only the shell knows stays marked."""
        names = {name: values for name in dict.fromkeys(MARK.findall(word.value)) if (values := self.known_as(name, folder, depth))} if depth < SCRIPTS else {}
        picks = [dict(zip(names, values)) for values in islice(product(*names.values()), 200)]
        if not names or len(picks) * len(word.value) * max(len(value) for values in names.values() for value in values) > 200_000:
            return [word.value]
        return [MARK.sub(lambda mark: pick.get(mark[1], mark[0]), word.value) for pick in picks]

    def known_as(self, name: str, folder: str, depth: int) -> list[str]:
        if name in self.values:
            key = name, folder, depth
            if key not in self.known_values and name not in self.asked:
                # In `a=$a/x` the second one is an earlier value, which stays unknown.
                self.asked.add(name)
                self.known_values[key] = [value for word in self.values[name] for value in self.expand(word, folder, depth + 1)][:50]
                self.asked.remove(name)
            return self.known_values.get(key, [])
        value = folder if name == 'PWD' else os.environ.get(name) if name in ('HOME', 'TMPDIR') else None
        return [value] if value else []

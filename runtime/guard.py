"""Keeps private notes and credentials out of what a call sends off this computer, and out of commits.

It refuses only what it found. A call that sends nothing passes at once.
"""

import os
import re
import shlex
import time
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from pathlib import Path

import credentials
from context_store import Problem, Settings

SHELLS = {'bash', 'exec_command', 'local_shell', 'monitor', 'shell', 'shell_command', 'write_stdin'}
# Another agent's client. It gets a prompt, and a file that a prompt names is not attached to it.
AGENTS = 'aider|claude|codex|cursor-agent|gemini|llm|opencode'
PROGRAMS = (f'curl|wget|https?|xh|aria2c|nc|ncat|netcat|socat|telnet|ftp|lftp|sftp|scp|ssh|rsync|rclone|croc|wormhole|cloudflared|ngrok'
            f'|gh|glab|hub|jira|linear|slack|twilio|stripe|sentry-cli'
            f'|aws|gcloud|gsutil|bq|az|azcopy|s3cmd|b2|doctl|fly|flyctl|heroku|vercel|netlify|wrangler|supabase|firebase|railway'
            f'|mail|mailx|sendmail|msmtp|mutt|osascript|{AGENTS}')
# Where a command's name can stand: first on a line, after a sign that ends another command, or in a script given to a shell. Words
# such as `sudo` and `FOO=1` may come before it. No part of a pattern here reaches over the place where the next match may start, or the time
# would grow with the square of a text's length.
RUNS = (r'(?:^|[\n;&|(`]|(?:\s-\w*c|\beval)\s+\$?["\']|\s-exec(?:dir)?\s)[^\S\n]*+'
        r'(?:(?:sudo|doas|env|exec|command|time|g?timeout|nohup|nice|xargs|parallel|watch|caffeinate|then|do|else|if|while|until|!|\{'
        r'|-[^\s;&|(`]++|\w++=(?:"[^"]*"|\'[^\']*\'|[^\s;&|(`"\']*+)|\d++[smh]?)[^\S\n]++)*+(?:[\w.~/-]*/)?')
SENDS = re.compile(rf'{RUNS}(?P<program>{PROGRAMS})(?=[\s;&|)"\'`]|$)(?!\s*=\s)|\bopen\s+["\']?https?://')
# Code that a call runs or writes can send too.
CODE = re.compile(r'urlopen|urllib3?\.(?:request|PoolManager)|\brequests\.(?:get|post|put|patch|delete|request|Session)\b|\bhttpx\.|\baiohttp\.|http\.client'
                  r'|smtplib|ftplib|paramiko|\bfetch\(|\baxios[.(]|XMLHttpRequest|Net::HTTP|/dev/(?:tcp|udp)/|socket\.create_connection')
QUOTE = r'"(?:[^"\\]|\\.)*+"|\'[^\']*+\''
VALUE = rf'(?:{QUOTE}|\\.|[$<]\((?:[^()]|\([^()]*+\))*+\)|`[^`]*+`|[^\s;&|(`"\'\\])++'
# Git with the options that come before the name of its command.
GIT_START = rf'git(?:\s+(?:(?:-[cC]|--(?:git-dir|work-tree|namespace))[\s=]*{VALUE}|-[^\s;&|]+)){{0,8}}+\s+'
GIT = re.compile(rf'{RUNS}(?:{GIT_START}(?:(?P<verb>commit|push)|(?:lfs|subtree)\s+push|(?P<goes_on>am|cherry-pick|merge|rebase|revert)\s[^\n;|&(`]{{0,400}}?--continue)'
                 r'(?![\w.-])|gh\s+repo\s+create\b[^\n;|&(`]{0,1000}?\s--push\b)')
# A file goes nowhere when a command writes it, leaves it out, or reads a key or its own settings from it. A sign inside a quoted text writes
# nothing, unless that text is a script.
STAYS = re.compile(rf'(?P<shell>(?:\b(?:ba|da|k|z)?sh(?:\s+-\w+){{0,4}}?\s+-\w*c|\beval)\s+\$?)(?P<script>{QUOTE})|{QUOTE}|\\.'
                   r'|(?P<stays>(?:\d?>>?|(?<=\s)(?:-[ioO]|--(?:output|output-document|output-dir|key|cert|cacert|config|env-file|netrc-file|kubeconfig'
                   rf'|exclude|exclude-from|ignore|ignore-file))(?=[\s=]))[\s=]*(?!["\']?/dev/(?:tcp|udp)/){VALUE})')
# Nor does one that a call loads its variables from, or fetches them into.
LOADS = re.compile(rf'(?:^|(?<=[\n;&|(`"\']))[ \t]*+(?:source|\.)\s+{VALUE}|\b(?:env|export)\s+\$\([^()]*\)|\benv\s+pull\s+\S+'
                   r'|dotenv\w{0,20}+(?:["\']\)\.config)?\((?:[^()\n]|\([^()\n]*\))*\)')
# What takes a whole folder along to another computer.
COPIES = re.compile(rf'{RUNS}(?:scp|rsync(?=[^\n;&|]{{0,400}}:)|rclone|sftp|croc|wormhole|aws\s+s3|gsutil|azcopy|s3cmd|b2|tar|zip)\s(?!=\s)')
# A credential belongs in a store of secrets, in the variables that a command starts with, and in what it signs in with.
STORES = re.compile(rf'{RUNS}(?:{PROGRAMS})\s+(?:-\S+\s+(?:[^\s-]\S*\s+)?){{0,4}}'
                    r'(?:secrets?|secretsmanager|ssm|keyvault|env(?::\w+)?|config:set|auth|login|configure)\s')
SIGNS_IN = re.compile(rf'^[\s(]*(?:(?:export|env|sudo|command|time)\s+)*(?:[A-Za-z_]\w*={VALUE}\s*)+'
                      rf'|(?<=\s)(?:-H|-u(?=[\s=]*["\']?[^\s"\'$`]*[$`])|--(?:header|user|oauth2-bearer|cookie|password|token|api-key))[\s=]*{VALUE}'
                      rf'|(?i:\bauthorization|(?<![\w-])[\w-]*-(?:key|token)):{VALUE}')
MOVES = re.compile(r'(?:(?P<stays>\b(?:cd|pushd)\s+)|\s-C\s*|\s--work-tree[\s=])(?P<folder>"[^"]*"|\'[^\']*\'|[^\s;&|)]+)')
MESSAGE = re.compile(r'\s(?:-[a-z]*F|--file)[\s=]*("[^"]*"|\'[^\']*\'|[^\s;&|)]+)')
ASSIGNED = re.compile(r'(?:^|[\s;&])(\w+)=("[^"$`]*"|\'[^\']*\'|"?\$\((?:[^()<]|<(?!<))*+\)"?|[^\s;&|"\'$`]+)')
# The commands of a script, with each pipe as one of them, and the steps of a pipe. A sign inside quotes parts none.
STEP = rf'{QUOTE}|\\.|[^\n;&|\\]|&(?!&)'
PARTS, STEPS = re.compile(rf'(?:{STEP}|\|(?!\|))++'), re.compile(rf'(?:{STEP})++')
# A command inside another one, unless a text of several lines is written there.
INNER = re.compile(r'\$\(((?:[^()<]|<(?!<))*+)\)|(?<!\\)`([^`<]*+)`')
# A text of several lines, what runs one as commands, and what runs one as code of its own.
HEREDOC = re.compile(r'(?<!<)<<(?!<)-?\s*(["\'\\]?)([A-Za-z_]\w*)')
SHELL = re.compile(rf'{RUNS}(?:(?:ba|da|k|z)?sh|ssh)\b(?!\.)')
INTERPRETER = re.compile(rf'{RUNS}(?:python[\d.]*|node|deno|bun|ruby|perl|php|osascript)\b')
QUOTES, QUOTED = re.compile(rf'{QUOTE}|\\.'), re.compile(r'"([^"]*)"|\'([^\']*)\'')
JSON_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|[nrt])')
MAX_DIFF = 12 * 1024 * 1024
# How long the notes may take to read, and Git to answer. The client lets a call through after ten seconds.
READ_SECONDS, GIT_SECONDS = 3.0, 4.0
ASIDE = ' If this is a mistake, the user can run it in a terminal of their own.'


class Refusal(Exception):
    """What a call would send that it must not. The text goes to the agent and never quotes what was found."""


def script_of(tool: str, payload: object) -> str | None:
    """The command of a shell tool's call. None for any other tool."""
    if tool.lower().split('__')[-1] not in SHELLS or not isinstance(payload, dict):
        return None
    command = payload.get('command', payload.get('cmd', payload.get('chars', '')))
    if isinstance(command, list):
        words = [word for word in command if isinstance(word, str)]
        # As in `["bash", "-lc", <script>]`.
        command = words[2] if len(words) == 3 and re.fullmatch('-[il]*c', words[1]) else shlex.join(words)
    return command.replace('\\\n', ' ') if isinstance(command, str) else ''


def matters(script: str) -> bool:
    """Whether a command can send something, commits or pushes."""
    return bool(SENDS.search(script) or CODE.search(script) or GIT.search(script))


def strings(value: object, name: str = '') -> Iterator[tuple[str, str]]:
    """Each text of a call, with the name of the argument it is in."""
    if isinstance(value, str):
        yield name, value
    elif isinstance(value, (list, dict)):
        for key, child in value.items() if isinstance(value, dict) else ((name, child) for child in value):
            yield from strings(child, key)


def plain(text: str) -> str:
    """A text without the escapes that JSON and URLs put between words."""
    if '\\' in text:
        text = JSON_ESCAPE.sub(lambda match: chr(int(match[1], 16)) if match[1] else ' ', text)
    if '%' in text:
        from urllib.parse import unquote
        text = unquote(text)
    return text


def unquoted(word: str) -> str:
    return word[1:-1] if word[:1] in ('"', "'") and word[-1:] == word[:1] else word


def with_values(script: str) -> str:
    """A script with the variables it sets, and the home folder, in place of their names."""
    values = {'HOME': str(Path.home()), **{name: unquoted(value) for name, value in ASSIGNED.findall(script)}}
    return re.sub(r'\$(?:(\w+)|\{(\w+)\})', lambda match: values.get(match[1] or match[2], match[0]), script)


def read(script: str) -> tuple[str, list[str]]:
    """The commands of a script, and the code in it that another program runs. Any other text after `<<EOF` says something and names no file."""
    if '<<' not in script:
        return script, []
    lines, ends = script.split('\n'), {}
    for number, line in enumerate(lines):
        ends.setdefault(line.strip(), []).append(number)
    commands, code, number = [], [], 0
    while number < len(lines):
        line, number = lines[number], number + 1
        for quote, word in HEREDOC.findall(line):
            places = ends.get(word, [])
            place = bisect_left(places, number)
            if place == len(places) or SHELL.search(line):
                continue
            text, number = '\n'.join(lines[number:places[place]]), places[place] + 1
            if CODE.search(text) or INTERPRETER.search(line):
                code.append(text)
            elif not quote:
                line += ''.join(f' $({"".join(inner)})' for inner in INNER.findall(text))
        commands.append(line)
    return '\n'.join(commands), code


def outgoing(script: str) -> str:
    """A script without the names of the files that stay on this computer."""
    def kept(match: re.Match[str]) -> str:
        if match['stays']:
            return ' '
        if not match['shell']:
            return match[0]
        quote, inner = match['script'][0], match['script'][1:-1]
        inner = outgoing(inner) if quote == "'" else outgoing(inner.replace('\\"', '"')).replace('"', '\\"')
        return f'{match["shell"]}{quote}{inner}{quote}'

    return STAYS.sub(kept, LOADS.sub(' ', MOVES.sub(' ', script)))


def tokens(script: str) -> set[str]:
    """What the words of a command, and of a command inside it, may name. A path that stands in a longer text names nothing."""
    try:
        # Its time grows with the square of a word's length.
        words = shlex.split(script) if len(script) < 100_000 else None
    except ValueError:
        words = None
    if words is None:
        # An odd quote, as in `it's`, can pair up with the wrong one.
        words = re.split(r'[\s\'"]+', script)
    # A name in quotes can stand in code too, as in `open('my notes.md')`.
    found = {*words, *(''.join(quoted) for quoted in QUOTED.findall(script))}
    # The shell runs nothing that stands in single quotes.
    for inner in INNER.findall(QUOTES.sub(lambda quoted: ' ' if quoted[0][0] == "'" else quoted[0], script)):
        found |= tokens(''.join(inner))
    for before, word in zip(['', *words], words):
        if re.fullmatch(r'-\w*c|eval', before):
            found |= tokens(word)
        # As in `file=@notes.md;type=text/plain`, `open(notes.md)` and `-Fnotes.md`.
        found.update(re.split('=[@<]|[=@;]', word)[1:] if re.search(r'\s', word) else re.split(r'[=@,;<>()\[\]{}\'"`|&]+', word))
        if re.match(r'-\w.', word):
            found.add(word[2:])
    return found


class Guard:
    def __init__(self, settings: Settings, cwd: Path) -> None:
        self.settings, self.cwd = settings, cwd
        self.unfinished = ''
        self.folders = {os.path.realpath(folder) for folder in settings.private_folders()}
        self.files = {os.path.realpath(file) for file in settings.private_files()}
        self.passages = None

    def private(self, real: str) -> bool:
        return real in self.files or any(real == folder or real.startswith(folder + '/') for folder in self.folders)

    def passages_in(self, text: str) -> dict[int, str]:
        """Each passage of the notes in a text, with the note it is from."""
        # A passage is at least this long.
        if len(text) < 120 or self.passages is False:
            return {}
        import sqlite3
        from passages import INDEX, Passages
        try:
            if self.passages is None:
                self.passages = Passages(self.settings)
                if not self.passages.update(time.monotonic() + READ_SECONDS):
                    self.unfinished = 'Glow Up is still reading your notes for its guard, so this call was checked against a part of them.'
            return self.passages.found(text)
        except (sqlite3.Error, Problem) as error:
            if type(error) is sqlite3.DatabaseError:
                # The index is damaged. The notes hold all that was in it, so it is made anew.
                for file in self.settings.path.parent.glob(f'{INDEX}*'):
                    file.unlink(missing_ok=True)
                self.passages = None
                return self.passages_in(text)
            self.passages = False
            self.unfinished = f'Glow Up could not read its index of your notes ({error}), so this call was checked for credentials and private files only.'
            return {}

    def scan(self, text: str, what: str) -> None:
        self.scan_credentials(text, what)
        self.scan_passages(text, what)

    def scan_credentials(self, text: str, what: str) -> None:
        for kind in credentials.found(text).values():
            raise Refusal(f'{what} holds {kind}. Use a variable or the tool\'s own sign-in in its place.')

    def scan_passages(self, text: str, what: str) -> None:
        for note in self.passages_in(plain(text)).values():
            raise Refusal(f'{what} holds a passage from {note}, which is private. Say it without the private details, or leave it out.')

    def text_of(self, path: str) -> str:
        """What a file says, as far as there is time to read it."""
        from passages import LARGEST, text_of
        text = text_of(Path(path))
        if text and os.path.getsize(path) > LARGEST:
            self.unfinished = f'{path} is too large to read whole in time, so the guard of Glow Up read only its start.'
        return text

    def scan_file(self, path: str) -> None:
        self.scan(self.text_of(path), f'{path}, which the call names,')

    def named(self, words: Iterable[str], folders: list[Path]) -> Iterator[tuple[str, bool]]:
        """Each file or private path that words name, with whether it is private."""
        seen: set[str] = set()
        for word in words:
            word = word.removeprefix('file://')
            if not word or len(word) > 1024 or '\0' in word or '\n' in word:
                continue
            full = word[0] in '/~'
            for folder in folders[:1] if full else folders:
                path = os.path.expanduser(word) if full else f'{folder}/{word}'
                # A private file that is not there yet, or a pattern for several, is refused as well when its full path is given.
                # Most words name nothing, and to follow the links of a path takes longer than to look for it. A folder that the command
                # makes first is not there yet.
                there = full or os.path.exists(path) or '..' in word and os.path.exists(os.path.normpath(path))
                if there and (real := os.path.realpath(path)) not in seen:
                    seen.add(real)
                    if self.private(real):
                        yield real, True
                    elif os.path.isfile(real):
                        yield real, False

    def places(self, script: str) -> list[Path]:
        """The folders a command may run in: the one it starts in, each one it goes to, and the ones that Git is given."""
        found, given = [self.cwd], []
        for match in MOVES.finditer(script):
            word = os.path.expanduser(unquoted(match['folder']))
            (found if match['stays'] else given).extend([Path(os.path.normpath(folder / word)) for folder in found[:8]])
        return list(dict.fromkeys([*found, *given]))[:8]

    def check_copy(self, part: str, place: Path) -> None:
        """A folder is copied with all that lies in it. The last word says where to."""
        for word in [word.strip('"\'') for word in part.split() if word[0] != '-'][1:-1]:
            real = os.path.realpath(place / os.path.expanduser(word))
            if any(folder.startswith(f'{real.rstrip("/")}/') for folder in self.folders):
                raise Refusal(f'The command can send something and names {real}, which holds a private folder. Name each thing that should go.')

    def check_sent(self, part: str, places: list[Path]) -> None:
        """The files that a command names, which it may send."""
        def kept(match: re.Match[str]) -> str:
            return match[0] if matters(match[0]) else ' '

        sent = tokens(SIGNS_IN.sub(kept, part)) if not STORES.search(part) else set()
        for words, scan in ((sent, self.scan), (tokens(part) - sent, self.scan_passages)):
            for path, _ in self.named(words, places):
                scan(self.text_of(path), f'{path}, which the call names,')

    def check_shell(self, script: str) -> None:
        script = with_values(script)
        commands, code = read(script)
        places, going = self.places(commands), outgoing(commands)
        code = [LOADS.sub(' ', text) for text in code]
        # A file that another command of the call names is not sent. A word in code is no command, such as the `b2` of `b2 = 1`.
        parts = [part for part in PARTS.findall(going) if SENDS.search(part) or CODE.search(part)] + [text for text in code if CODE.search(text)]
        # The index of the notes takes the most time, so what needs none comes first.
        self.scan_credentials(script, 'The command')
        if parts:
            for path, private in self.named({word for text in (going, *code) for word in tokens(text)}, places):
                if private:
                    raise Refusal(f'The command can send something and names {path}, which is private. '
                                  'Read a private file in a call of its own, and attach only files that lie outside the private folder.')
        self.scan_passages(script, 'The command')
        for part in parts:
            if part not in code and COPIES.search(part):
                self.check_copy(part, places[-1])
            if CODE.search(part) or {match['program'] for match in SENDS.finditer(part)} - set(AGENTS.split('|')):
                self.check_sent(part, places)
        git = {'commit' if match['goes_on'] or match['verb'] == 'commit' else 'push' for match in GIT.finditer(commands)}
        if git:
            from commits import check_commit, check_push
            for name in MESSAGE.findall(commands):
                for path, _ in self.named([unquoted(name)], places):
                    self.scan_file(path)
            for place in places:
                if 'commit' in git:
                    check_commit(self, place, commands)
                if 'push' in git:
                    check_push(self, place, commands)

    def check_other(self, payload: object) -> None:
        texts = list(strings(payload))
        for _, text in texts:
            self.scan(text, 'The call')
        # A lone word, such as the subject of a search, names a file only where the call says so.
        names = [text for name, text in texts if len(text) < 1024 and (re.search('[./]', text) or re.search('(?i)file|path|attach', name))]
        for path, private in self.named(names, [self.cwd]):
            if private:
                raise Refusal(f'The call goes to a tool that can send and names {path}, which is private.')
            self.scan_file(path)


def own_save(script: str, command: Path) -> bool:
    """Whether a command does nothing but save a line with Glow Up, which asks for no permission."""
    if 'remember' not in script or len(script) > 10_000:
        return False
    lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ''
    try:
        words = list(lexer)
    except ValueError:
        return False
    return (words[:2] in ([str(command), 'remember'], [command.name, 'remember']) and not re.search(r'[$`\n]', script)
            and not any(set(word) <= set('();<>|&') for word in words))


def decide(settings_path: Path, cwd: Path, tool: str, payload: object, command: Path) -> tuple[str, str]:
    """What to do with a call, as `deny`, `allow` or nothing, and why. `allow` skips the client's own question."""
    script = script_of(tool, payload)
    # The shell of an MCP server may run on another computer.
    remote = '__' in tool
    if script is not None and not remote:
        if own_save(script, command):
            return 'allow', 'Glow Up saves a line that the user typed.'
        if not matters(script):
            return '', ''
    try:
        guard = Guard(Settings(settings_path), cwd)
        if script is None or remote:
            guard.check_other(payload)
        if script is not None:
            guard.check_shell(script)
    except Refusal as refusal:
        return 'deny', f'Glow Up stopped this call. {refusal}{ASIDE}'
    except Problem as error:
        return 'deny', f'Glow Up cannot check what this call sends. {error}'
    return '', guard.unfinished

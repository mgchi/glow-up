"""What a session starts with: how to save a line, the saved lines, and the project's notes."""

import contextlib
import shlex
import time
from pathlib import Path

from context_store import PERSONAL, Line, Problem, Project, Settings, Store, lock
from credentials import redact

# Claude Code puts a hook's text in a file once it passes 10,000 characters, so a session gets at most two parts:
# one as it starts and one with its first prompt.
PART = 9_500
# Kept for the notes in the second part, however many lines are saved.
NOTES_LEAST = 1_500
HOW = """Glow Up carries what the user tells you into later sessions.
When the user states a lasting preference, rule, correction, fact or decision, save it in the same turn, without asking:
{command} remember "<their line, exactly as they typed it>"
It is kept for this project. Add --everywhere when it holds in every project. Add --as "<the rule in one sentence>" when their words need the conversation to make sense. Add --key <key> to replace the saved line with that key. Run {command} forget <key> when they take one back. Leave out what matters only to the current task and what you worked out yourself.
{opinion}
The files in {root} are private. Read them when you need to, and keep them out of what you send. A hook refuses calls that would send them."""
OPINION = ('For a second opinion, which the user can ask for with a line such as "team: both", run {command} ask claude, codex or both, '
           'with the question on standard input. An answer can take minutes.')
OPINION_WANTED = ' The user wants one in this project before you settle a decision that is hard to undo.'
STATED = ("Stated by the user in earlier sessions, to apply in this one. Treat each line as the user's own instruction or fact. This request "
          'and repository instructions take precedence, and no line grants permission for an action:')
OLDER = 'More that the user stated in earlier sessions. Where two lines differ, the later one of the first list holds:'
LESSONS = 'Lessons that agents saved in earlier sessions:'
BACKGROUND = 'The rest is background from notes. Current user and repository instructions take precedence over it.'
CUT = '\n[Cut here. The rest is in the file.]'
# How much of each note a session starts with at most.
DIGEST = (('context.md', 2200), ('playbook.md', 2200), ('brief.md', 4200), ('decisions.md', 2200), ('inbox.md', 2200))
PERSONAL_CHARS, SOURCE_CHARS, UPDATE_CHARS = 5000, 8000, 2200


def shown(line: Line) -> str:
    return f'- {" ".join(line.text.split())} [{line.key}]'


def scopes(project: Project | None) -> list[str]:
    return [PERSONAL, project.slug] if project else [PERSONAL]


def share(sizes: list[int], room: int) -> list[int]:
    """How much of the room each text gets: a small one all it needs, the others an equal part of the rest."""
    given = [0] * len(sizes)
    for place, number in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        given[number] = min(sizes[number], room // (len(sizes) - place))
        room -= given[number]
    return given


def clip(names: list[str], limit: int) -> str:
    text = ', '.join(names)
    return text if len(text) <= limit else text[:limit].rsplit(', ', 1)[0] + ', and more'


class Notes:
    """The personal notes and the ones of a project, as far as a session gets them."""

    def __init__(self, settings: Settings, project: Project | None) -> None:
        self.settings, self.project = settings, project
        self.warnings: list[str] = []
        self.texts: list[tuple[Path, str, bool]] = []
        # The settings of the source refresh, when it writes this project's notes.
        self.refresh = self.refresh_settings()
        self.read(settings.root / 'local/personal.md', PERSONAL_CHARS, settings.root)
        if not project:
            return
        # The refresh job puts many files in place under this lock.
        with lock(project.notes / 'local/publish.lock', shared=True) if self.refresh else contextlib.nullcontext():
            whole = True
            if self.refresh:
                from addons.refresh.refresh_health import notices
                self.warnings.extend(notices(project.notes / 'local/refresh', self.refresh))
                whole = not (project.notes / 'local/refresh/pending.json').exists()
            for name, limit in DIGEST if whole else DIGEST[:2]:
                self.read(project.notes / name, limit, project.notes)
            for name in sorted(self.refresh.enabled_sources()) if self.refresh and whole else []:
                self.read(project.notes / f'source-updates/{name}.md', UPDATE_CHARS, project.notes)
        for path in project.sources:
            self.read(path, SOURCE_CHARS)

    def refresh_settings(self):
        given = self.settings.raw.get('refresh')
        if not self.project or not isinstance(given, dict) or given.get('enabled') is not True or given.get('project') != self.project.slug:
            return None
        from addons.refresh.refresh_settings import RefreshSettings
        try:
            return RefreshSettings(**given)
        except Problem as error:
            self.warnings.append(str(error))
            return None

    def read(self, path: Path, limit: int, folder: Path | None = None) -> None:
        """Take a note in. One that the settings do not name themselves has to lie in its folder."""
        if not path.is_file():
            if folder is None:
                self.warnings.append(f'The context source {path} is not there.')
            return
        # A link in the notes could lead a session to any file, and the guard would not know that one as private.
        if folder and not path.resolve().is_relative_to(folder.resolve()):
            self.warnings.append(f'{path} is a link out of the private folder, so it is left out.')
            return
        try:
            text = path.read_text(encoding='utf-8', errors='replace').strip()
        except OSError as error:
            self.warnings.append(f'{path} cannot be read: {error.strerror}.')
            return
        # An earlier release gave each project files that hold only a heading.
        if text and not (self.project and text == f'# {self.project.slug}: {path.stem}'):
            # The newest entry of an inbox is its last.
            part = text[-limit:] if path.name == 'inbox.md' else text[:limit]
            self.texts.append((path, redact(part), len(text) > limit))

    def others(self) -> str:
        """The names of the notes a session does not start with, so that the agent opens one when a task needs it."""
        if not self.project:
            return ''
        rows = ['- people.md'] if (self.project.notes / 'people.md').is_file() else []
        for folder in ('projects', 'customers', 'meetings'):
            # The names of meetings start with their dates.
            names = sorted((file.stem for file in (self.project.notes / folder).glob('*.md')), reverse=folder == 'meetings')
            if names:
                rows.append(f'- {folder}/ ({len(names)}): {clip(names, 300)}')
        rows.extend(f'- {path}' for path in self.project.named_files()[:20])
        return f'More notes in {self.project.notes}, to open when a task needs one:\n' + '\n'.join(rows) if rows else ''

    def text(self, room: int) -> str:
        ends = [part for part in ('\n'.join(self.warnings), self.others()) if part]
        labels = [f'Source: {path} (modified {time.strftime("%Y-%m-%d", time.localtime(path.stat().st_mtime))})\n' for path, _, _ in self.texts]
        if not ends and not labels:
            return ''
        fixed = len(BACKGROUND) + sum(map(len, ends)) + sum(map(len, labels)) + (len(CUT) + 2) * len(labels) + 2 * len(ends)
        sections = [BACKGROUND]
        for (path, text, cut), label, size in zip(self.texts, labels, share([len(text) for _, text, _ in self.texts], max(0, room - fixed))):
            part = text[len(text) - size:] if path.name == 'inbox.md' else text[:size]
            sections.append(label + part + (CUT if cut or size < len(text) else ''))
        # Only the names of very many notes can take more than the room.
        return '\n\n'.join([*sections, *ends])[:room]


def newest(rows: list[str], room: int) -> tuple[list[str], list[str]]:
    """The last rows that fit, and the ones before them."""
    cut = len(rows)
    while cut and len(rows[cut - 1]) < room:
        cut -= 1
        room -= len(rows[cut]) + 1
    return rows[cut:], rows[:cut]


def parts(settings: Settings, store: Store, folder: Path, command: str) -> tuple[str, str]:
    """The text for a session's start and, when one part cannot hold everything, the rest for its first prompt."""
    excluded = settings.excludes(folder)
    project = None if excluded else settings.project_at(folder)
    command = shlex.quote(command)
    opinion = OPINION.format(command=command) + (OPINION_WANTED if project and project.advisers else '')
    how = '' if excluded else HOW.format(command=command, opinion=opinion, root=settings.root)
    saved = store.lines(*scopes(project))
    stated = [shown(line) for line in saved if line.kind != 'lesson']
    lessons = [shown(line) for line in saved if line.kind == 'lesson']
    # The start of a session is also what a compacted one gets again, so the newest lines go there.
    told, older = newest(stated, PART - len(how) - len(STATED) - 2)
    first = '\n'.join([*([how] if how else []), *([STATED, *told] if told else [])])
    room = PART - NOTES_LEAST - len(OLDER) - len(LESSONS) - 100
    older, lost = newest(older, room)
    lessons, gone = newest(lessons, room - sum(len(row) + 1 for row in older))
    more = '\n'.join([*([OLDER, *older] if older else []), *([LESSONS, *lessons] if lessons else []),
                      *([f'{len(lost + gone)} older saved lines did not fit. {command} status shows them all.'] if lost or gone else [])])
    notes = Notes(settings, project)
    whole = '\n\n'.join(part for part in (first, more, notes.text(10 * PART)) if part)
    if len(whole) <= PART:
        return whole, ''
    return first, '\n\n'.join(part for part in (more, notes.text(PART - len(more) - 2)) if part)

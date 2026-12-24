"""The pages name commands that work, the defaults of this release and files that exist."""

import contextlib
import io
import json
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

from agent_context import VERSION
from commands import parser
from operating_config import OPTIONS
from second_opinion import DEFAULTS, TIMEOUT

ROOT = Path(__file__).resolve().parent.parent
PAGES = [*sorted(ROOT.glob('*.md')), ROOT / 'evals/README.md', *sorted((ROOT / 'docs').glob('*.md'))]


class DocumentationTests(unittest.TestCase):
    def test_every_command_in_a_shell_example_parses(self) -> None:
        checked = 0
        for page in PAGES:
            for block in re.findall(r'^ *```sh\n(.*?)```', page.read_text(), re.DOTALL | re.MULTILINE):
                for line in block.replace('\\\n', ' ').splitlines():
                    for part in line.split(' | '):
                        words = shlex.split(part, comments=True)
                        if not words or Path(words[0]).name != 'glow-up':
                            continue
                        checked += 1
                        with self.subTest(page=page.name, line=line.strip()), contextlib.redirect_stderr(io.StringIO()):
                            try:
                                parser().parse_args(words[1:])
                            except SystemExit:
                                self.fail('The documented command does not parse.')
        self.assertGreater(checked, 20)

    def test_every_command_in_a_table_or_a_sentence_is_one(self) -> None:
        commands = set(parser()._subparsers._group_actions[0].choices)
        for page in PAGES:
            if page.name != 'CHANGELOG.md':
                for name in re.findall(r'`(?:~/\.local/bin/)?glow-up ([a-z]+)', page.read_text()):
                    with self.subTest(page=page.name, name=name):
                        self.assertIn(name, commands)

    def test_every_setting_has_a_row_with_its_default(self) -> None:
        for key, (default, _, _) in OPTIONS.items():
            page = ROOT / 'docs' / ('refresh.md' if key.startswith('refresh.') else 'settings.md')
            name = re.sub(r'^refresh\.sources\.\w+', 'refresh.sources.<name>', key)
            shown = 'none' if default == '' else json.dumps(int(default) if isinstance(default, float) and default.is_integer() else default).strip('"')
            with self.subTest(key=key):
                row = next((line for line in page.read_text().splitlines() if line.startswith(f'| `{name}` |')), '')
                self.assertRegex(row.split('|')[2] if row else '', rf'(?<![\w.-]){re.escape(shown)}(?![\w.-])')

    def test_the_second_opinion_page_names_the_defaults(self) -> None:
        page = (ROOT / 'docs/second-opinion.md').read_text()
        for default in DEFAULTS.values():
            self.assertIn(f'`{default["model"]}`', page)
            self.assertIn(f'`{default["effort"]}` effort', page)
        self.assertIn(f'{TIMEOUT} seconds', ' '.join(page.split()))

    def test_relative_links_point_at_files_and_headings_that_exist(self) -> None:
        for page in PAGES:
            for target in re.findall(r'\]\(([^)\s]+)\)', page.read_text()):
                if '://' in target:
                    continue
                with self.subTest(page=page.name, target=target):
                    name, _, heading = target.partition('#')
                    file = page.parent / name if name else page
                    self.assertTrue(file.exists())
                    if heading:
                        titles = re.findall(r'^#+ (.+)$', file.read_text(), re.MULTILINE)
                        self.assertIn(heading, [re.sub(r'[^\w -]', '', title.lower()).replace(' ', '-') for title in titles])

    def test_the_contributing_page_names_every_module(self) -> None:
        page = (ROOT / 'CONTRIBUTING.md').read_text()
        for file in (ROOT / 'runtime').glob('*.py'):
            if not file.name.startswith('test_'):
                self.assertIn(f'`runtime/{file.name}`', page)
        for name in re.findall(r'`((?:runtime|scripts|evals)/[\w./-]+)`', page):
            self.assertTrue((ROOT / name.split()[0]).exists(), name)


class ReleaseTests(unittest.TestCase):
    def notes(self, tag: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(ROOT / 'scripts/release-notes'), tag], capture_output=True, text=True, check=False)

    def test_the_changelog_leads_with_the_version_the_command_prints(self) -> None:
        first = re.search(r'^## (\S+)', (ROOT / 'CHANGELOG.md').read_text(), re.MULTILINE)
        self.assertEqual(first[1] if first else '', VERSION)

    def test_release_notes_are_the_changelog_entry_of_the_tag(self) -> None:
        notes = self.notes(f'v{VERSION}')
        self.assertEqual(notes.returncode, 0, notes.stderr)
        self.assertIn('- ', notes.stdout)
        self.assertNotIn('## ', notes.stdout.replace('### ', ''))
        self.assertNotEqual(self.notes('v0.0.0').returncode, 0)

    def test_each_paragraph_and_item_is_one_line(self) -> None:
        # GitHub shows a release's line breaks as written, so a wrapped changelog line would break in the middle of a sentence.
        lines = self.notes(f'v{VERSION}').stdout.splitlines()
        self.assertEqual([after for before, after in zip(lines, lines[1:]) if before.strip() and after.strip() and not after.startswith('- ')], [])


if __name__ == '__main__':
    unittest.main()

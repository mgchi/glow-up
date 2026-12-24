"""Glow Up stays inside the budgets of docs/scope.md."""

import ast
import json
import re
import statistics
import subprocess
import sys
import time
import unittest
from pathlib import Path

from commands import parser
from context_store import Settings, Store
from operating_config import OPTIONS
from session_text import parts
from test_support import Sandbox

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / 'runtime'
MODULES = [file for file in RUNTIME.rglob('*.py') if not file.name.startswith('test_')]


def budget(what: str) -> int:
    row = re.search(rf'^\| {re.escape(what)} \| ([\d,]+) \|$', (ROOT / 'docs/scope.md').read_text(), re.MULTILINE)
    if not row:
        raise AssertionError(f'docs/scope.md has no budget for: {what}')
    return int(row[1].replace(',', ''))


class BudgetTests(Sandbox):
    def test_the_code_stays_small(self) -> None:
        self.assertLessEqual(sum(len(file.read_text().splitlines()) for file in MODULES), budget('Lines of code, tests aside'))

    def test_the_commands_and_settings_stay_few(self) -> None:
        self.assertLessEqual(len(parser()._subparsers._group_actions[0].choices), budget('Commands'))
        self.assertLessEqual(len([key for key in OPTIONS if not key.startswith('refresh.')]), budget('Settings, add-ons aside'))

    def test_the_pages_that_everyone_reads_stay_short(self) -> None:
        self.assertLessEqual(len((ROOT / 'README.md').read_text().split()), budget('Words in the README'))
        self.assertLessEqual(len((ROOT / 'docs/privacy.md').read_text().split()), budget('Words in the privacy page'))

    def test_a_session_pays_little_before_the_users_own_lines(self) -> None:
        self.configure(project={'advisers': True})
        settings = Settings(self.settings_path)
        first, rest = parts(settings, Store(settings), self.app, '/Users/somebody/.local/bin/glow-up')
        self.assertEqual(rest, '')
        # English text runs to about four characters per token. Three leaves room for paths.
        self.assertLessEqual(len(first) / 3, budget('Tokens a session pays before your own lines and notes'))

    def test_it_needs_no_package(self) -> None:
        self.assertEqual(budget('Python packages, add-ons aside'), 0)
        own = {file.stem for file in MODULES} | {'addons'}
        for file in MODULES:
            if file.name == 'refresh_context.py':
                continue
            for node in ast.walk(ast.parse(file.read_text())):
                names = [node.module] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
                for name in names:
                    self.assertIn(name.split('.')[0], sys.stdlib_module_names | own, file.name)

    def test_a_tool_call_waits_only_a_moment(self) -> None:
        def median(command: list[str], text: str = '') -> float:
            took = []
            for _ in range(9):
                started = time.monotonic()
                subprocess.run(command, input=text, capture_output=True, text=True, cwd=RUNTIME, check=True)
                took.append(1000 * (time.monotonic() - started))
            return statistics.median(took)

        python = [sys.executable, '-E', '-s', '-S']
        # A shared computer can need longer than this just to start Python.
        most = max(budget('Milliseconds a tool call waits'), 4 * median([*python, '-c', '']))
        for tool, given in (('Read', {'file_path': 'x'}), ('Bash', {'command': 'make test'}), ('Bash', {'command': 'curl https://example.invalid'})):
            event = json.dumps({'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(self.app), 'tool_name': tool, 'tool_input': given})
            with self.subTest(tool=tool, given=given):
                self.assertLess(median([*python, 'agent_context.py', '--settings', str(self.settings_path), 'hook', '--client', 'claude'], event), most)


if __name__ == '__main__':
    unittest.main()

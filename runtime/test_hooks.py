"""What the hooks answer a client, and that nothing in them can hold up or stop a session."""

import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import hooks
from test_support import PASSAGE, TOKEN, Sandbox

NOTICE = '<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n</task-notification>'
SHIP = 'Always deploy with make ship.'


class SessionTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.store.save('my-app', 'deploy', SHIP, SHIP, 'prompt-1')

    def test_every_kind_of_start_brings_the_lines(self) -> None:
        for source in ('startup', 'resume', 'clear', 'compact'):
            with self.subTest(source=source):
                answer = self.hook('SessionStart', source=source)
                self.assertEqual(answer['hookSpecificOutput']['hookEventName'], 'SessionStart')
                self.assertIn(SHIP, answer['hookSpecificOutput']['additionalContext'])
                # The person is told once.
                self.assertEqual(answer.get('systemMessage'), 'Glow Up: 1 saved line for my-app.' if source == 'startup' else None)

    def test_a_long_context_comes_in_two_parts_and_the_second_once(self) -> None:
        self.write(self.notes / 'context.md', 'A made-up note. ' * 200)
        self.write(self.notes / 'brief.md', 'The brief. ' * 500)
        self.write(self.context / 'local/personal.md', 'About me. ' * 600)
        first = self.hook('SessionStart', source='startup')['hookSpecificOutput']['additionalContext']
        self.assertIn(SHIP, first)
        self.assertNotIn('A made-up note.', first)
        # Another session's prompt does not take it.
        self.assertEqual(self.types('Hello.', session_id='session-2'), {})
        rest = self.types('Hello.')['hookSpecificOutput']
        self.assertEqual(rest['hookEventName'], 'UserPromptSubmit')
        self.assertIn('A made-up note.', rest['additionalContext'])
        self.assertLess(max(len(first), len(rest['additionalContext'])), 10_000)
        self.assertEqual(self.types('Hello again.'), {})

    def test_a_turn_needs_no_step_of_its_own(self) -> None:
        # Glow Up 0.3 opened a run for each prompt and held the turn at its end.
        self.assertEqual(self.types('Fix the login page.'), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='Done.'), {})
        self.assertFalse((self.context / 'local/runs').exists())

    def test_only_what_a_person_typed_is_recorded(self) -> None:
        for prompt in (NOTICE, f'{NOTICE}\n{NOTICE}\n', '', ' \n'):
            self.assertEqual(self.types(prompt), {})
        self.assertEqual(self.store.prompts(), [])
        self.types(f'{NOTICE}\n{SHIP}')
        [(_, prompt)] = self.store.prompts()
        self.assertIn(SHIP, prompt)

    def test_many_notices_before_a_typed_text_take_no_time(self) -> None:
        started = time.monotonic()
        self.types(f'{NOTICE}\n' * 200 + SHIP)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual([prompt for _, prompt in self.store.prompts()], [SHIP])

    def test_an_excluded_repository_gets_the_lines_and_records_nothing(self) -> None:
        self.store.save('personal', 'style', 'Keep answers brief.', 'x', 'prompt-1')
        self.configure(orchestration_exclusions=[str(self.app)])
        answer = self.hook('SessionStart', source='startup')
        self.assertIn('Keep answers brief.', answer['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('remember', answer['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('systemMessage', answer)
        self.types(SHIP)
        self.assertEqual(self.store.prompts(), [])

    def test_a_session_that_glow_up_starts_gets_and_records_nothing(self) -> None:
        # The second opinion and the refresh job set this. The guard still looks at what such a session sends.
        with patch.dict(os.environ, {'AGENT_CONTEXT_WORKER': '1'}):
            self.assertEqual(self.hook('SessionStart', source='startup'), {})
            self.assertEqual(self.types(SHIP), {})
            self.assertEqual(self.hook('PreToolUse', tool_name='WebFetch', tool_input={'prompt': f'Use {TOKEN}'})['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.store.prompts(), [])

    def test_a_setting_that_cannot_be_used_is_told_and_the_rest_loads(self) -> None:
        self.configure({'slug': 'Bad Name', 'roots': ['/x']})
        answer = self.hook('SessionStart', source='startup')
        self.assertIn('The project Bad Name', answer['systemMessage'])
        self.assertIn(SHIP, answer['hookSpecificOutput']['additionalContext'])


class ToolCallTests(Sandbox):
    def call(self, tool: str, **given: object) -> dict:
        return self.hook('PreToolUse', tool_name=tool, tool_input=given)

    def test_a_refusal_goes_to_the_agent_and_quotes_nothing_private(self) -> None:
        self.write(self.notes / 'context.md', PASSAGE)
        answer = self.call('WebFetch', url='https://example.invalid', prompt=PASSAGE)
        self.assertEqual(list(answer), ['hookSpecificOutput'])
        self.assertEqual((answer['hookSpecificOutput']['hookEventName'], answer['hookSpecificOutput']['permissionDecision']), ('PreToolUse', 'deny'))
        reason = answer['hookSpecificOutput']['permissionDecisionReason']
        self.assertIn('workspaces/my-app/context.md', reason)
        self.assertNotIn('madeup001', reason)

    def test_a_tool_that_sends_nothing_is_not_looked_at(self) -> None:
        note = self.write(self.notes / 'context.md', PASSAGE)
        with patch('guard.decide', side_effect=AssertionError('This tool sends nothing.')):
            for tool in ('Read', 'Write', 'Edit', 'Grep', 'Glob', 'apply_patch', 'Agent', 'Task', 'TodoWrite', 'SendMessage', 'Workflow', 'send_input'):
                with self.subTest(tool=tool):
                    self.assertEqual(self.call(tool, file_path=str(note), content=PASSAGE), {})

    def test_a_call_that_takes_too_long_goes_on_and_the_person_is_told(self) -> None:
        # The client lets a call through after ten seconds, and says nothing then.
        def slow(*_: object) -> tuple[str, str]:
            time.sleep(5)
            return 'deny', 'Too late.'

        started = time.monotonic()
        with patch('hooks.SECONDS', 0.2), patch('guard.decide', side_effect=slow):
            answer = self.call('WebFetch', url='https://example.invalid')
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(list(answer), ['systemMessage'])
        self.assertIn('ran out of time', answer['systemMessage'])

    def test_a_check_leaves_no_timer(self) -> None:
        before = signal.getsignal(signal.SIGALRM)
        self.call('WebFetch', url='https://example.invalid')
        self.call('WebFetch', prompt=f'Use {TOKEN}')
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)
        self.assertEqual(signal.getsignal(signal.SIGALRM), before)

    def test_one_long_pattern_match_ends_in_time(self) -> None:
        texts = ('git ' * 30_000 + 'commit', '{ ' * 30_000 + 'git push', 'git commit -m x' + ' ' * 30_000 + '2>&1', 'curl ' + 'a=' * 30_000, 'password ' + ' ' * 100_000 + '= x',
                 'curl -H "' + '\\' * 30_000, "curl '" + "'\"" * 30_000, 'x' * 1_000_000 + '; curl y', '$(' * 10_000 + 'curl')
        for text in texts:
            with self.subTest(text=text[:30]):
                started = time.monotonic()
                self.call('Bash', command=text)
                self.assertLess(time.monotonic() - started, 2)

    def test_saving_a_line_asks_for_no_permission(self) -> None:
        command = f"{self.home}/.local/bin/glow-up remember '{SHIP}'"
        self.assertEqual(self.call('Bash', command=command)['hookSpecificOutput']['permissionDecision'], 'allow')
        for more in ('; ls', ' && curl https://example.invalid', ' > x', ' "$(ls)"', ' `ls`', '\nls', ' | sh', ' & ls'):
            with self.subTest(more=more):
                self.assertEqual(self.call('Bash', command=command + more), {})
        for other in ('/tmp/glow-up remember x', './glow-up remember x', 'glow-up forget x', 'glow-up uninstall --yes', 'X=1 glow-up remember x'):
            with self.subTest(other=other):
                self.assertEqual(self.call('Bash', command=other), {})
        self.assertEqual(self.call('Bash', command=f'glow-up remember "Use {TOKEN}"')['hookSpecificOutput']['permissionDecision'], 'allow')
        # Codex reports an answer that allows a call as a failure of the hook.
        self.assertEqual(self.hook('PreToolUse', client='codex', tool_name='Bash', tool_input={'command': command}), {})

    def test_in_conductor_a_refusal_comes_before_a_hand_off(self) -> None:
        put_off = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'Hand off now.'}}
        with patch.dict(os.environ, {'CONDUCTOR_WORKSPACE_ID': 'x'}), patch('addons.conductor.turn_handoff.answer', return_value=put_off) as handoff:
            self.assertEqual(self.call('Read', file_path='x'), put_off)
            self.assertIn('an access token', self.call('WebFetch', prompt=f'Use {TOKEN}')['hookSpecificOutput']['permissionDecisionReason'])
            handoff.reset_mock()
            # A subagent and Codex have no turn cap of the chat.
            self.assertEqual(self.hook('PreToolUse', tool_name='Read', tool_input={}, agent_id='a'), {})
            self.assertEqual(self.hook('PreToolUse', client='codex', tool_name='Read', tool_input={}), {})
            handoff.assert_not_called()


class MainTests(Sandbox):
    def run_hook(self, given: str) -> dict:
        with patch('sys.stdin', io.StringIO(given)), redirect_stdout(io.StringIO()) as said:
            self.assertEqual(hooks.main(self.settings_path, ['--client', 'claude']), 0)
        return json.loads(said.getvalue() or '{}')

    def event(self, name: str, **more: object) -> str:
        return json.dumps({'hook_event_name': name, 'session_id': 's', 'cwd': str(self.app), **more})

    def test_no_failure_stops_a_session(self) -> None:
        start = self.event('SessionStart', source='startup')
        for broken in ('', '{', '[]', 'null'):
            with self.subTest(input=broken):
                self.assertIn('could not do its part', self.run_hook(broken)['systemMessage'])
        self.assertEqual(self.run_hook('{}'), {})
        with patch('session_text.parts', side_effect=sqlite3.DatabaseError('file is not a database')):
            self.assertIn('file is not a database', self.run_hook(start)['systemMessage'])
        self.write(self.settings_path, '{"context_root": 3}')
        self.assertIn('must be a full path', self.run_hook(start)['systemMessage'])
        self.settings_path.unlink()
        answer = self.run_hook(start)
        self.assertEqual(list(answer), ['systemMessage'])
        self.assertIn('Run ./install in your Glow Up clone.', answer['systemMessage'])
        self.assertIn('glow-up status', answer['systemMessage'])

    def test_a_call_that_sends_waits_for_settings_that_can_be_read(self) -> None:
        self.settings_path.unlink()
        sent = self.run_hook(self.event('PreToolUse', tool_name='WebFetch', tool_input={'prompt': 'Hello.'}))['hookSpecificOutput']
        self.assertEqual(sent['permissionDecision'], 'deny')
        self.assertIn('Run ./install', sent['permissionDecisionReason'])
        for tool, given in (('Bash', {'command': 'make test'}), ('Read', {'file_path': 'x'})):
            self.assertEqual(self.run_hook(self.event('PreToolUse', tool_name=tool, tool_input=given)), {})

    def test_a_tool_call_loads_only_the_standard_library_and_little_of_it(self) -> None:
        # A tool call waits for this. Each of these takes longer to load than the whole check.
        heavy = {'pydantic', 'tomlkit', 'asyncio', 'argparse', 'dataclasses', 'typing', 'inspect', 'urllib.request', 'concurrent.futures', 'sqlite3'}
        entry = Path(hooks.__file__).with_name('agent_context.py')
        code = ('import runpy, sys\nsys.argv = sys.argv[1:]\ntry:\n    runpy.run_path(sys.argv[0], run_name="__main__")\n'
                'finally:\n    print("\\n".join(sys.modules), file=sys.stderr)\n')
        for tool, given in (('Read', {'file_path': 'x'}), ('Bash', {'command': 'make test'})):
            done = subprocess.run([sys.executable, '-E', '-s', '-S', '-c', code, str(entry), '--settings', str(self.settings_path), 'hook', '--client', 'claude'],
                                  cwd=entry.parent, input=self.event('PreToolUse', tool_name=tool, tool_input=given), capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode, done.stdout), (0, ''), done.stderr)
            self.assertEqual(heavy & set(done.stderr.split()), set())


if __name__ == '__main__':
    unittest.main()

"""The second opinion, asked of stand-ins for the two clients. Nothing here can reach a model."""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_support import PASSAGE, TOKEN, Sandbox

# Writes down how it was called, then answers as its mode says.
CLIENT = r'''#!/bin/sh
seen="$HOME/seen-$(basename "$0")"
printf '%s\n' "$@" > "$seen"
cat > "$seen.stdin"
env > "$seen.env"
ls -A > "$seen.folder"
while [ $# -gt 0 ]; do
    [ "$1" = --output-last-message ] && answer="$2"
    shift
done
case "$(cat "$HOME/mode-$(basename "$0")" 2>/dev/null)" in
    fail) echo 'Login expired. It said held-by-the-environment' >&2; exit 7 ;;
    error) echo '{"type": "result", "is_error": true, "result": "Not this time."}'; exit 0 ;;
    empty) exit 0 ;;
    text) echo 'No JSON here.'; exit 0 ;;
    slow) sleep 30 & echo $! > "$seen.child"; sleep 30 ;;
    events) echo '[{"type": "system"}, {"type": "result", "result": " From a list of events. "}]' ;;
    large) head -c 3000000 /dev/zero | tr '\0' 'x' >&2; echo '{"type": "result", "result": "Large."}'; [ -n "$answer" ] && echo Large. > "$answer" ;;
    *) echo '{"type": "result", "result": "Claude says yes."}'; [ -n "$answer" ] && echo 'Codex says no.' > "$answer" ;;
esac
exit 0
'''


class OpinionTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        for name in ('claude', 'codex'):
            self.write(self.home / 'bin' / name, CLIENT).chmod(0o755)
        nothing = open(os.devnull, encoding='utf-8')
        self.addCleanup(nothing.close)
        for part in (patch.dict(os.environ, {'PATH': f'{self.home}/bin:/usr/bin:/bin'}), patch('sys.stdin', nothing)):
            part.start()
            self.addCleanup(part.stop)

    def mode(self, **modes: str) -> None:
        for name, mode in modes.items():
            self.write(self.home / f'mode-{name}', mode)

    def seen(self, name: str, part: str = '') -> str:
        return (self.home / f'seen-{name}{part}').read_text()

    def options(self, name: str) -> dict[str, str]:
        words = self.seen(name).split('\n')
        return {word: words[number + 1] for number, word in enumerate(words[:-1]) if word.startswith('-') and word != '-c'}

    def test_both_answer_with_the_defaults(self) -> None:
        said = self.glow_up('ask', 'both', 'One queue or two?')
        self.assertIn('## Claude (claude-fable-5-2, max effort)\n\nClaude says yes.', said)
        self.assertIn('## Codex (gpt-6.3-astra, max effort)\n\nCodex says no.', said)
        for name in ('claude', 'codex'):
            self.assertEqual(self.seen(name, '.stdin'), 'One queue or two?')

    def test_the_model_gets_no_tools_no_files_and_no_settings_of_the_user(self) -> None:
        with patch.dict(os.environ, {'CLAUDECODE': '1', 'CLAUDE_CODE_ENTRYPOINT': 'cli'}):
            self.glow_up('ask', 'both', 'x')
        claude, codex = self.options('claude'), self.options('codex')
        self.assertEqual((claude['--tools'], claude['--mcp-config'], claude['--output-format']), ('', '{"mcpServers": {}}', 'json'))
        self.assertLess({'-p', '--safe-mode', '--strict-mcp-config', '--no-session-persistence'}, set(claude))
        self.assertEqual(codex['--sandbox'], 'read-only')
        self.assertLess({'--ephemeral', '--ignore-user-config', '--skip-git-repo-check'}, set(codex))
        words = self.seen('codex')
        for part in ('exec\n', 'approval_policy="never"', 'mcp_servers={}', 'web_search="disabled"', '--disable\nshell_tool\n', '--disable\nhooks\n'):
            self.assertIn(part, words)
        for name in ('claude', 'codex'):
            environment = self.seen(name, '.env')
            self.assertIn('AGENT_CONTEXT_WORKER=1\n', environment)
            self.assertNotIn('CLAUDECODE=', environment)
            self.assertNotIn('CLAUDE_CODE_ENTRYPOINT=', environment)
            self.assertEqual(self.seen(name, '.folder'), '')

    def test_a_model_is_chosen_by_the_call_then_the_project_then_the_settings(self) -> None:
        def asked() -> tuple[str, str]:
            return self.options('claude')['--model'], self.options('claude')['--effort']

        self.glow_up('config', 'set', 'ask.claude.model', 'claude-opus-5-6')
        self.glow_up('ask', 'claude', 'x')
        self.assertEqual(asked(), ('claude-opus-5-6', 'max'))
        self.configure(project={'adviser_overrides': {'claude': {'model': 'toolkit-default', 'effort': 'high'}}}, ask={'claude': {'model': 'claude-opus-5-6', 'effort': 'low'}})
        self.glow_up('ask', 'claude', 'x')
        self.assertEqual(asked(), ('claude-opus-5-6', 'high'))
        self.glow_up('ask', 'claude', 'x', cwd=self.home)
        self.assertEqual(asked(), ('claude-opus-5-6', 'low'))
        self.glow_up('ask', 'claude', 'x', '--model', 'claude-haiku-5-5', '--effort', 'medium')
        self.assertEqual(asked(), ('claude-haiku-5-5', 'medium'))
        self.configure(ask={'claude': {'effort': 'extreme'}})
        self.assertIn('Efforts are low, medium', self.glow_up('ask', 'claude', 'x', status=1))
        self.assertIn('is not one it can take', self.glow_up('ask', 'codex', 'x', '--model', 'no such model', status=1))

    def test_one_that_fails_leaves_the_other_ones_answer(self) -> None:
        self.mode(codex='fail')
        with patch.dict(os.environ, {'MADE_UP_TOKEN': 'held-by-the-environment'}):
            said = self.glow_up('ask', 'both', 'x')
        self.assertIn('Claude says yes.', said)
        self.assertIn('Codex gave no answer (exit code 7). It said: Login expired. It said [REDACTED]', said)
        self.mode(claude='error')
        self.assertIn('Claude gave no answer (exit code 0). It said: Not this time.', self.glow_up('ask', 'both', 'x', status=1))

    def test_what_is_no_answer(self) -> None:
        for mode in ('empty', 'text', 'error', 'fail'):
            self.mode(claude=mode, codex=mode)
            for name in ('claude', 'codex'):
                with self.subTest(name=name, mode=mode):
                    self.assertIn('gave no answer', self.glow_up('ask', name, 'x', status=1))
        self.mode(claude='events')
        self.assertIn('From a list of events.', self.glow_up('ask', 'claude', 'x'))

    def test_a_long_question_and_long_output_do_not_block(self) -> None:
        self.mode(claude='large', codex='large')
        question = 'word ' * 60_000
        self.assertEqual(self.glow_up('ask', 'both', question).count('Large.'), 2)
        self.assertEqual(self.seen('claude', '.stdin'), question.strip())

    def child_of(self, name: str) -> int:
        """What a slow client started, once it has."""
        child = self.home / f'seen-{name}.child'
        for _ in range(500):
            if child.is_file() and (number := child.read_text().strip()):
                child.unlink()
                return int(number)
            time.sleep(0.02)
        self.fail('The client did not start.')

    def assert_ended(self, *children: int) -> None:
        for child in children:
            for _ in range(100):
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail('What the client started still runs.')

    def test_a_command_that_is_stopped_ends_the_paid_calls_it_started(self) -> None:
        self.mode(claude='slow', codex='slow')
        # A shell's background job ignores SIGINT and so does all it starts, unless something handles the signal in between.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        for sent in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGKILL):
            with self.subTest(sent=sent.name):
                asked = subprocess.Popen([sys.executable, Path(__file__).with_name('agent_context.py'), '--settings', self.settings_path, 'ask', 'both', 'x'],
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                children = self.child_of('claude'), self.child_of('codex')
                asked.send_signal(sent)
                try:
                    said = asked.communicate(timeout=10)[1]
                finally:
                    asked.kill()
                self.assertNotEqual(asked.returncode, 0)
                self.assertNotIn('Traceback', said)
                self.assert_ended(*children)

    def test_an_answer_is_told_as_soon_as_it_is_there(self) -> None:
        # The answer that is in was paid for, also when the command is stopped before the other one comes.
        for slow, other in (('claude', 'Codex says no.'), ('codex', 'Claude says yes.')):
            with self.subTest(slow=slow):
                self.mode(**{'claude': '', 'codex': '', slow: 'slow'})
                asked = subprocess.Popen([sys.executable, Path(__file__).with_name('agent_context.py'), '--settings', self.settings_path, 'ask', 'both', 'x'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
                said = asked.stdout.readline() + asked.stdout.readline() + asked.stdout.readline()
                self.assertIn(other, said)
                child = self.child_of(slow)
                asked.kill()
                asked.communicate()
                self.assert_ended(child)

    def test_a_client_that_takes_too_long_ends_with_all_it_started(self) -> None:
        self.mode(claude='slow')
        started = time.monotonic()
        self.assertIn('No answer within 0.5 seconds.', self.glow_up('ask', 'claude', 'x', '--timeout', '0.5', status=1))
        self.assertLess(time.monotonic() - started, 20)
        self.assert_ended(self.child_of('claude'))
        self.configure(ask={'timeout': 0.4})
        self.assertIn('No answer within 0.4 seconds.', self.glow_up('ask', 'claude', 'x', status=1))

    def test_a_client_that_is_not_there(self) -> None:
        (self.home / 'bin/codex').unlink()
        self.assertIn('The `codex` command could not start. Install Codex and sign in to it first.', self.glow_up('ask', 'codex', 'x', status=1))

    def test_nothing_private_is_sent(self) -> None:
        self.write(self.notes / 'context.md', PASSAGE)
        self.write(self.home / 'question.txt', f'Use {TOKEN}?')
        for words, reason in ((('ask', 'both', PASSAGE), 'a passage from workspaces/my-app/context.md'), (('ask', 'claude', '--file', self.home / 'question.txt'), 'an access token'), (('ask', 'claude', ' '), 'Put the question on standard input'),
                              (('ask', 'claude', 'x' * 400_001), 'under 400,000 characters')):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.glow_up(*words, status=1))
        self.assertEqual(list(self.home.glob('seen-*')), [])

    def test_the_question_comes_from_standard_input_or_a_file(self) -> None:
        self.write(self.home / 'question.txt', 'From a file.\n')
        self.glow_up('ask', 'claude', '--file', self.home / 'question.txt')
        self.assertEqual(self.seen('claude', '.stdin'), 'From a file.')
        read, write = os.pipe()
        os.write(write, 'From a pipe.\n'.encode())
        os.close(write)
        with open(read, encoding='utf-8') as given, patch('sys.stdin', given):
            self.glow_up('ask', 'claude')
        self.assertEqual(self.seen('claude', '.stdin'), 'From a pipe.')

    def test_what_is_piped_in_comes_with_the_question(self) -> None:
        def ask(*words: object, more: bytes) -> str:
            read, write = os.pipe()
            os.write(write, more)
            os.close(write)
            with open(read, encoding='utf-8') as given, patch('sys.stdin', given):
                self.glow_up('ask', 'claude', *words)
            return self.seen('claude', '.stdin')

        self.assertEqual(ask('Is this diff safe?', more=b'+one line\n'), 'Is this diff safe?\n\n+one line')
        self.assertEqual(ask('Is this diff safe?', more=b''), 'Is this diff safe?')
        self.write(self.home / 'question.txt', 'From a file.\n')
        self.assertEqual(ask('--file', self.home / 'question.txt', more=b'caf\xe9\n'), 'From a file.\n\ncaf\ufffd')
        self.assertEqual(ask('Is this plan sound?', '--file', self.home / 'question.txt', more=b''), 'Is this plan sound?\n\nFrom a file.')

    def test_a_pipe_that_is_slow_is_waited_for(self) -> None:
        # As in `make test | tail -5 | glow-up ask claude "Why does this fail?"`. The answer to half a question costs as much.
        for words, reason in ((['Why does this fail?'], 'To ask without it, add </dev/null.'), ([], 'Glow Up waits for what is piped in.')):
            read, write = os.pipe()
            later = threading.Timer(0.5, lambda end=write: (os.write(end, b'FAILED\n'), os.close(end)))
            later.start()
            with open(read, encoding='utf-8') as given, patch('sys.stdin', given), patch('commands.INPUT_SECONDS', 0.1):
                self.assertIn(reason, self.glow_up('ask', 'claude', *words))
            later.join()
            self.assertEqual(self.seen('claude', '.stdin'), '\n\n'.join([*words, 'FAILED']))

    def test_an_input_that_stays_open_and_silent_holds_nothing_up(self) -> None:
        # Claude Code can give a command a socket that stays open. No shell pipes a text through one.
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        started = time.monotonic()
        with ours, ours.makefile(encoding='utf-8') as given, patch('sys.stdin', given), patch('commands.INPUT_SECONDS', 30):
            said = self.glow_up('ask', 'claude', 'Three queues?')
        self.assertEqual((self.seen('claude', '.stdin'), 'piped in' in said), ('Three queues?', False))
        self.assertLess(time.monotonic() - started, 20)
        with patch('sys.stdin', None):
            self.glow_up('ask', 'claude', 'No input at all?')
        self.assertEqual(self.seen('claude', '.stdin'), 'No input at all?')


if __name__ == '__main__':
    unittest.main()

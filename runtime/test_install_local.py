"""Installing in a new home, and bringing the files of an earlier release up to date without touching what is the user's own.

`scripts/check-updates` does the same with the real earlier releases.
"""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import hooks
import install_local
from agent_context import VERSION
from context_store import Problem, Settings, Store
from install_local import END, START, install, main, new_settings, with_hooks, without_prompt, without_section
from test_support import Sandbox

SECTION = f'{START}\nUse the context-workflow skill.\n{END}\n'
OTHER = {'type': 'command', 'command': 'another-tool'}
OLD_SKILL = 'Settings live at `/home/sam/.config/agent-context/settings.json`.\n'


def tree(home: Path) -> dict[str, object]:
    return {str(path.relative_to(home)): os.readlink(path) if path.is_symlink() else (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in home.rglob('*') if path.is_symlink() or path.is_file()}


class InstallTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.claude, self.codex_hooks, self.codex = (self.home / name for name in ('.claude/settings.json', '.codex/hooks.json', '.codex/config.toml'))
        self.runtime = self.home / '.local/share/agent-context'

    def ours(self, client: str) -> dict:
        return {'type': 'command', 'command': f'{self.home}/.local/bin/agent-context hook --client {client}', 'timeout': 10}

    def hooks_of(self, path: Path) -> dict:
        return json.loads(path.read_text())['hooks']

    def earlier(self, version: str = '0.3.7') -> None:
        self.write(self.runtime / 'agent_context.py', f'VERSION = "{version}"\n')
        self.write(self.runtime / 'installation.json', json.dumps({'revision': '0' * 40, 'source': str(self.home / 'clone')}))


class NewHomeTests(InstallTests):
    def setUp(self) -> None:
        super().setUp()
        self.settings_path.unlink()

    def test_a_new_home_gets_the_command_the_hooks_and_nothing_else(self) -> None:
        said = install(self.home)
        self.assertIn('is installed. Restart your agent sessions', said)
        self.assertIn('open /hooks', said)
        self.assertEqual(json.loads(self.settings_path.read_text()), {'context_root': f'{self.home}/context'})
        earlier, current = (self.home / '.local/bin' / name for name in ('agent-context', 'glow-up'))
        self.assertEqual(current.read_text(), earlier.read_text())
        self.assertEqual(current.stat().st_mode & 0o777, 0o700)
        # Only the hand-off in Conductor, which runs Claude Code, has something to do when a turn stops.
        self.assertEqual(self.hooks_of(self.claude), {event: [{'hooks': [self.ours('claude')]}] for event in ('SessionStart', 'UserPromptSubmit', 'PreToolUse', 'Stop')})
        longer = {'hooks': [{**self.ours('codex'), 'additionalContextLimit': 5000}]}
        self.assertEqual(self.hooks_of(self.codex_hooks), {'SessionStart': [longer], 'UserPromptSubmit': [longer], 'PreToolUse': [{'hooks': [self.ours('codex')]}]})
        self.assertEqual(tomllib.loads(self.codex.read_text()), {'features': {'hooks': True}})
        written = {name for name in tree(self.home) if not name.startswith(('.local/share/agent-context/', 'code/'))}
        self.assertEqual(written, {'.local/bin/glow-up', '.local/bin/agent-context', '.claude/settings.json', '.codex/hooks.json', '.codex/config.toml', '.config/agent-context/settings.json',
                                   '.config/agent-context/install.lock', '.config/agent-context/guard-index.sqlite3', 'context/local/state.sqlite3'})

    def test_it_names_the_command_as_the_shell_finds_it(self) -> None:
        self.assertIn(f'{self.home}/.local/bin/glow-up status shows it.', install(self.home))
        shutil.rmtree(self.runtime)
        with patch.dict(os.environ, {'PATH': f'{self.home}/.local/bin:{os.environ["PATH"]}'}):
            self.assertIn('start with. glow-up status shows it.', install(self.home))

    def test_the_runtime_holds_what_runs_and_says_where_it_came_from(self) -> None:
        install(self.home)
        for name in ('agent_context.py', 'hooks.py', 'addons/conductor/turn_handoff.py', 'addons/refresh/templates/refresh-prompt.md', 'addons/refresh/requirements.txt'):
            self.assertEqual((self.runtime / name).read_text(), (install_local.SOURCE / name).read_text())
        self.assertEqual([path.name for path in self.runtime.rglob('*.py') if path.name.startswith(('test_', 'install_'))], [])
        manifest = json.loads((self.runtime / 'installation.json').read_text())
        self.assertEqual((len(manifest['revision']), manifest['source']), (40, str(install_local.SOURCE.parent)))

    def test_a_second_run_changes_nothing(self) -> None:
        install(self.home)
        before = tree(self.home)
        self.assertEqual(install(self.home), 'Already installed. Nothing changed.')
        self.assertEqual(tree(self.home), before)

    def test_a_first_installation_that_stopped_partway_says_what_to_do_next(self) -> None:
        with patch('install_local.back_up', side_effect=OSError('No space left on device')), patch('sys.argv', ['install_local.py', '--home', str(self.home)]):
            self.write(self.claude, '{}')
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(main(), 1)
        self.assertRegex(said.getvalue(), r'did not finish\. No space left on device\nTo finish it, run ./install in /')
        with patch('install_local.atomic_text', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            install(self.home)
        self.assertIn(f'Glow Up {VERSION} is installed. Restart your agent sessions', install(self.home))

    def test_the_guard_answers_before_a_client_stops_waiting(self) -> None:
        install(self.home)
        for path in (self.claude, self.codex_hooks):
            self.assertGreaterEqual(self.hooks_of(path)['PreToolUse'][0]['hooks'][0]['timeout'] - hooks.SECONDS, 2)

    def test_a_home_whose_name_needs_quoting(self) -> None:
        home = self.home / "o'brien home"
        install(home)
        self.assertEqual(json.loads((home / '.claude/settings.json').read_text())['hooks']['PreToolUse'][0]['hooks'][0]['command'],
                         f"'{str(home).replace(chr(39), chr(39) + chr(34) + chr(39) + chr(34) + chr(39))}/.local/bin/agent-context' hook --client claude")
        self.assertEqual(install(home), 'Already installed. Nothing changed.')


class OwnFilesTests(InstallTests):
    def test_models_hooks_comments_and_modes_of_the_user_stay(self) -> None:
        guard = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'existing-guard'}]}
        self.write(self.claude, json.dumps({'model': 'native', 'hooks': {'PreToolUse': [guard], 'Stop': [{'hooks': [OTHER]}]}})).chmod(0o640)
        self.write(self.codex, '# Retain this comment.\nmodel = "native"\n[features]\nexisting = true\n')
        install(self.home)
        document = json.loads(self.claude.read_text())
        self.assertEqual((document['model'], document['hooks']['PreToolUse'][0], document['hooks']['Stop'][0]), ('native', guard, {'hooks': [OTHER]}))
        self.assertEqual(self.claude.stat().st_mode & 0o777, 0o640)
        self.assertIn('# Retain this comment.', self.codex.read_text())
        self.assertEqual(tomllib.loads(self.codex.read_text()), {'model': 'native', 'features': {'existing': True, 'hooks': True}})

    def test_every_hook_keeps_its_place(self) -> None:
        # Codex approves a hook in its place in the list, and skips one that moved.
        install(self.home)
        for path in (self.claude, self.codex_hooks):
            document = json.loads(path.read_text())
            for groups in document['hooks'].values():
                groups[-1]['hooks'].append(OTHER)
                groups.append({'matcher': '^Bash$', 'hooks': [OTHER]})
            wanted = json.dumps(document)
            for groups in document['hooks'].values():
                groups[-2]['hooks'][0]['timeout'] = 5
            self.write(path, json.dumps(document))
            install(self.home)
            self.assertEqual(json.loads(path.read_text()), json.loads(wanted))

    def test_a_limit_that_someone_put_on_the_guard_is_lifted(self) -> None:
        ours = self.ours('codex')
        for others in ([], [OTHER]):
            document = {'hooks': {'PreToolUse': [{'matcher': '^Bash$', 'hooks': [ours, *others]}]}}
            groups = with_hooks(document, 'codex', ours['command'])['hooks']['PreToolUse']
            self.assertEqual(groups, [*([{'matcher': '^Bash$', 'hooks': others}] if others else []), {'hooks': [ours]}])

    def test_the_stop_hook_goes_unless_another_hook_would_move(self) -> None:
        ours, first, last = self.ours('codex'), {'hooks': [OTHER]}, {'hooks': [{'type': 'command', 'command': 'last'}]}
        for groups, left in (([{'hooks': [ours]}], None), ([first, {'hooks': [ours]}], [first]), ([{'hooks': [ours]}, last], [{'hooks': [ours]}, last]), ([{'hooks': [ours, OTHER]}], [{'hooks': [ours, OTHER]}])):
            with self.subTest(groups=groups):
                self.assertEqual(with_hooks({'hooks': {'Stop': groups}}, 'codex', ours['command'])['hooks'].get('Stop'), left)

    def test_a_linked_file_is_written_where_it_lies(self) -> None:
        kept = self.write(self.home / 'dotfiles/claude.json', '{"model": "native"}')
        self.claude.parent.mkdir()
        self.claude.symlink_to(kept)
        install(self.home)
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(set(json.loads(kept.read_text())), {'model', 'hooks'})

    def test_a_command_of_another_tool_is_kept(self) -> None:
        command, linked = (self.home / '.local/bin' / name for name in ('agent-context', 'glow-up'))
        self.write(command, '#!/bin/sh\necho another tool\n')
        other = self.write(self.home / 'tool/run', '#!/bin/sh\necho a linked tool\n')
        linked.symlink_to(other)
        backup = Path(install(self.home).rsplit(' ', 1)[1])
        self.assertIn('another tool', (backup / '.local__bin__agent-context').read_text())
        self.assertIn('a linked tool', other.read_text())
        self.assertEqual((linked.is_symlink(), linked.read_text()), (False, command.read_text()))

    def test_a_skill_of_the_users_own_stays(self) -> None:
        skill = self.write(self.home / '.claude/skills/context-workflow/SKILL.md', 'How I work.')
        install(self.home)
        self.assertEqual(skill.read_text(), 'How I work.')

    def test_hooks_that_are_off_in_codex_stay_off(self) -> None:
        self.write(self.codex, '[features]\nhooks = false\n')
        self.assertIn(f'Codex runs no hooks yet: set hooks = true under [features] in {self.codex}.', install(self.home))
        self.assertEqual(self.codex.read_text(), '[features]\nhooks = false\n')

    def test_empty_files_and_other_encodings_stop_nothing(self) -> None:
        self.earlier()
        for path in (self.claude, self.codex_hooks):
            self.write(path, '\n')
        rules = self.home / '.claude/CLAUDE.md'
        for text, told in (('Café rules.\n', False), (f'Café rules.\n{SECTION}', True)):
            with self.subTest(told=told):
                rules.write_bytes(text.encode('latin-1'))
                self.assertEqual(f'Take the old Glow Up section out of {rules} yourself' in install(self.home), told)
                self.assertEqual(rules.read_bytes(), text.encode('latin-1'))
                self.earlier()
        self.assertEqual(set(self.hooks_of(self.claude)), {'SessionStart', 'UserPromptSubmit', 'PreToolUse', 'Stop'})

    def test_a_file_that_cannot_be_read_stops_it_before_any_change(self) -> None:
        for path, text in ((self.claude, '{'), (self.codex_hooks, '[]'), (self.claude, '{"hooks": {"Stop": [3]}}'), (self.settings_path, '{"context_root": '), (self.settings_path, '{"context_root": "~"}')):
            with self.subTest(path=path.name, text=text):
                self.configure()
                for file in (self.claude, self.codex_hooks):
                    file.unlink(missing_ok=True)
                self.write(path, text)
                before = tree(self.home)
                with self.assertRaisesRegex(Problem, path.name):
                    install(self.home)
                self.assertEqual({name: held for name, held in tree(self.home).items() if not name.endswith('install.lock')}, {name: held for name, held in before.items() if not name.endswith('install.lock')})

    def test_a_failure_puts_every_file_back(self) -> None:
        self.write(self.claude, '{"model": "native"}').chmod(0o640)
        self.write(self.home / '.claude/CLAUDE.md', f'My rules.\n\n{SECTION}')
        before = tree(self.home)
        write = install_local.write_all.__globals__['atomic_text']

        def failing(path: Path, text: str, mode: int = 0o600) -> None:
            if path.name == 'CLAUDE.md' and 'context-workflow' not in text:
                raise OSError('The disk is full.')
            write(path, text, mode)

        with patch('uninstall_local.atomic_text', side_effect=failing), self.assertRaisesRegex(OSError, 'disk is full'):
            install(self.home)
        after = tree(self.home)
        self.assertEqual([name for name in before if after.get(name) != before[name]], [])
        self.assertEqual([name for name in after if name not in before and not name.startswith('.config/agent-context/')], [])
        # The next run does the whole of it.
        install(self.home)
        self.assertEqual((self.home / '.claude/CLAUDE.md').read_text(), 'My rules.\n')


class EarlierReleaseTests(InstallTests):
    def test_the_changelog_entry_is_shown_once(self) -> None:
        self.earlier()
        said = install(self.home)
        self.assertIn(f'Glow Up is updated from 0.3.7 to {install_local.VERSION}. Restart your agent sessions.\n\n## {install_local.VERSION} (', said)
        self.assertEqual(said.count('\n## '), 1)
        self.assertEqual(install(self.home), 'Already installed. Nothing changed.')

    def test_an_update_that_stops_partway_is_carried_out_by_the_next(self) -> None:
        self.earlier()
        old, record = self.write(self.runtime / 'tool_privacy.py', 'x'), self.runtime / 'installation.json'
        with patch('install_local.remove', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            install(self.home)
        # `glow-up update` installs again unless this file names the newest commit.
        self.assertEqual(json.loads(record.read_text())['revision'], '0' * 40)
        self.assertIn(f'is updated from an earlier release to {VERSION}.', install(self.home))
        self.assertEqual((old.exists(), json.loads(record.read_text())['version']), (False, VERSION))
        self.assertEqual(install(self.home), 'Already installed. Nothing changed.')

    def test_a_leftover_that_cannot_be_removed_is_named_and_stops_nothing(self) -> None:
        self.earlier()
        skill = self.write(self.home / '.claude/skills/context-workflow/SKILL.md', OLD_SKILL)
        job = self.write(self.home / 'Library/LaunchAgents/local.agent-context-maintenance.plist', 'x')
        skill.parent.chmod(0o500)
        self.addCleanup(skill.parent.chmod, 0o700)
        self.assertIn(f'{skill} could not be removed: Permission denied.', install(self.home))
        self.assertEqual((skill.exists(), job.exists(), (self.runtime / 'installation.json').exists()), (True, False, True))

    def test_skills_in_a_linked_folder_go_and_the_link_stays(self) -> None:
        self.earlier()
        skill = self.write(self.home / 'dotfiles/skills/context-workflow/SKILL.md', OLD_SKILL)
        (self.home / '.claude').mkdir()
        (self.home / '.claude/skills').symlink_to(self.home / 'dotfiles/skills')
        self.assertIn('is updated from 0.3.7', install(self.home))
        self.assertEqual((skill.exists(), (self.home / '.claude/skills').is_symlink()), (False, True))

    def test_files_that_left_the_runtime_are_removed(self) -> None:
        # https://github.com/mgchi/glow-up/issues/28
        self.earlier()
        for name in ('tool_privacy.py', 'templates/workflow-skill.md', '__pycache__/tool_privacy.cpython-314.pyc', '.venv/lib/python3.14/site-packages/kept.py'):
            self.write(self.runtime / name, 'x')
        install(self.home)
        self.assertEqual([name for name in ('tool_privacy.py', 'templates', '__pycache__/tool_privacy.cpython-314.pyc') if (self.runtime / name).exists()], [])
        self.assertTrue((self.runtime / '.venv/lib/python3.14/site-packages/kept.py').is_file())

    def test_the_section_leaves_the_instruction_files_and_the_rest_stays(self) -> None:
        self.earlier()
        shared, codex, claude = (self.home / name for name in ('.agents/AGENTS.md', '.codex/AGENTS.md', '.claude/CLAUDE.md'))
        self.write(shared, f'# My rules\n\nKeep these.\n\n{SECTION}\nAnd these.\n').chmod(0o640)
        self.write(codex, SECTION)
        claude.parent.mkdir()
        claude.symlink_to('../.agents/AGENTS.md')
        said = install(self.home)
        self.assertEqual((shared.read_text(), shared.stat().st_mode & 0o777), ('# My rules\n\nKeep these.\n\nAnd these.\n', 0o640))
        self.assertFalse(codex.exists())
        self.assertEqual(os.readlink(claude), '../.agents/AGENTS.md')
        backup = Path(said.rsplit(' ', 1)[1])
        self.assertIn(START, (backup / '.agents__AGENTS.md').read_text())

    def test_a_section_whose_markers_were_moved_is_left_to_the_user(self) -> None:
        for text in (f'{START}\nmissing end', f'{END}\n{START}\n', f'{SECTION}{SECTION}', f'x {START}\n{END}\n'):
            with self.subTest(text=text):
                self.assertIsNone(without_section(text))
        self.assertEqual(without_section('My rules.\n'), 'My rules.\n')
        self.earlier()
        rules = self.write(self.home / '.claude/CLAUDE.md', f'{START}\nmissing end')
        self.assertIn(f'Take the old Glow Up section out of {rules} yourself', install(self.home))
        self.assertEqual(rules.read_text(), f'{START}\nmissing end')

    def test_the_first_releases_prompt_leaves_conductors_settings(self) -> None:
        self.earlier('0.1.0')
        text = f'# Keep this.\n[models]\nlead = "native"\n\n[prompts]\ngeneral = """\nMy instructions.\n\n{SECTION}"""\nother = "x"\n'
        conductor = self.write(self.home / '.conductor/settings.toml', text)
        install(self.home)
        self.assertIn('# Keep this.', conductor.read_text())
        self.assertEqual(tomllib.loads(conductor.read_text()), {'models': {'lead': 'native'}, 'prompts': {'general': 'My instructions.', 'other': 'x'}})
        for other in (text.replace(END, ''), f'[[invalid {START}', f'[prompts]\nother = "{START}{END}"\n'):
            self.assertIsNone(without_prompt(other))

    def test_the_skills_go_unless_the_user_changed_one(self) -> None:
        self.earlier()
        for name in ('context-workflow', 'project-context'):
            self.write(self.home / f'.claude/skills/{name}/SKILL.md', f'{OLD_SKILL}My own line.')
            alias = self.home / f'.agents/skills/{name}'
            alias.parent.mkdir(parents=True, exist_ok=True)
            alias.symlink_to(f'../../.claude/skills/{name}')
        said = install(self.home)
        self.assertFalse((self.home / '.claude/skills/context-workflow').exists())
        self.assertFalse((self.home / '.agents/skills/context-workflow').is_symlink())
        # Every update wrote this one anew. What the user put in it since is in the backup.
        self.assertIn('My own line.', (Path(said.rsplit(' ', 1)[1]) / '.claude__skills__context-workflow__SKILL.md').read_text())
        self.assertIn(f'You changed {self.home}/.claude/skills/project-context/SKILL.md, so it stays.', said)
        self.assertTrue((self.home / '.agents/skills/project-context').exists())

    def test_what_earlier_releases_kept_for_themselves_goes(self) -> None:
        self.earlier()
        gone = ['.config/agent-context/settings.json.index/x', '.config/agent-context/settings.json.prompts/x', '.config/agent-context/preference-import.json', 'Library/LaunchAgents/local.agent-context-maintenance.plist',
                'context/local/cleanup.lock', 'context/local/runs/run-old/run.json']
        for name in gone:
            self.write(self.home / name, 'x')
        os.utime(self.context / 'local/runs/run-old', (time.time() - 200_000,) * 2)
        now = self.write(self.context / 'local/runs/run-now/run.json', 'x')
        mine = self.write(self.context / 'local/personal.md', 'About me.\n')
        self.write(self.context / 'local/tasks/mine.json', '{}')
        with patch('install_local.subprocess.run', side_effect=install_local.subprocess.run) as started:
            install(self.home)
        self.assertEqual([name for name in gone if (self.home / name).exists()], [])
        # A session that started before the update may still use its folder, and the rest is the user's.
        self.assertTrue(now.exists() and mine.exists() and (self.context / 'local/tasks/mine.json').exists())
        self.assertEqual([call.args[0][0] for call in started.call_args_list if 'launchctl' in call.args[0][0]], [])

    @unittest.skipUnless(os.uname().sysname == 'Darwin', 'The daily job was a launch agent of macOS.')
    def test_the_daily_job_ends_in_the_users_own_home(self) -> None:
        self.earlier()
        job = self.write(self.home / 'Library/LaunchAgents/local.agent-context-maintenance.plist', 'x')
        stopped = []

        def run(words: list[str], **options: object) -> object:
            if words[0] != '/bin/launchctl':
                return real(words, **options)
            stopped.append((words[1:], job.exists()))

        real = install_local.subprocess.run
        with patch('install_local.subprocess.run', side_effect=run), patch('install_local.pwd.getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home))):
            install(self.home)
        self.assertEqual(stopped, [(['bootout', f'gui/{os.getuid()}/local.agent-context-maintenance'], False)])


class SettingsTests(InstallTests):
    def test_only_what_the_user_chose_is_kept(self) -> None:
        old = {'context_root': '/x/context', 'packet_chars': 10000, 'run_days': 30, 'capture_days': 7, 'call_timeout': 480, 'max_memory': 400, 'orchestration_exclusions': [], 'core_memory_keys': ['a'], 'mine': 3,
               'providers': [{'name': 'claude', 'command': ['claude'], 'model': 'toolkit-default', 'effort': 'toolkit-default'}, {'name': 'codex', 'model': 'earlier-model', 'effort': 'max'}],
               'projects': [{'slug': 'one', 'roots': ['/one'], 'common_dirs': [], 'advisers': False, 'source_max_age_days': 3, 'context_dir': None, 'context_sources': ['/a.md']}, {'slug': 'two', 'roots': ['/two']}],
               'refresh': {'enabled': True, 'project': 'one', 'github_repo': 'x/y', 'max_window_days': 7, 'model': 'opus', 'sources': {}, 'resource_root': f'{self.home}/.context-refresh'}}
        new = {'context_root': '/x/context', 'mine': 3, 'ask': {'codex': {'model': 'earlier-model'}}, 'projects': [{'slug': 'one', 'roots': ['/one'], 'context_sources': ['/a.md']}, {'advisers': True, 'slug': 'two', 'roots': ['/two']}],
               'refresh': {'enabled': True, 'project': 'one', 'github_repo': 'x/y', 'model': 'opus'}}
        self.assertEqual(new_settings(old, self.home), new)
        self.assertEqual(new_settings(new, self.home), new)
        self.assertEqual(new_settings({**old, 'call_timeout': 900, 'refresh': {'enabled': False}}, self.home)['ask'], {'timeout': 900, 'codex': {'model': 'earlier-model'}})
        self.assertNotIn('refresh', new_settings({**old, 'refresh': {'enabled': False}}, self.home))

    def test_a_model_that_the_user_pinned_stays_and_a_default_of_the_first_release_does_not(self) -> None:
        pinned = {'providers': [{'name': 'codex', 'model': 'gpt-6-astra', 'effort': 'toolkit-default'}], 'packet_chars': 8000}
        self.assertEqual(new_settings(pinned, self.home)['ask'], {'codex': {'model': 'gpt-6-astra'}})
        self.earlier('0.1.0')
        self.configure(providers=[{'name': name, 'command': [name], 'model': model, 'effort': 'max'} for name, model in (('claude', 'claude-fable-5-1'), ('codex', 'gpt-6-astra'))])
        install(self.home)
        self.assertNotIn('ask', json.loads(self.settings_path.read_text()))

    def test_a_refresh_setting_never_stops_an_update(self) -> None:
        # 0.3 took half an hour. The other one was never a value it could have.
        for value, told in ((0.5, False), ('often', True)):
            with self.subTest(value=value):
                self.earlier()
                self.configure(refresh={'stale_after_hours': value})
                self.assertEqual('refresh.stale_after_hours' in install(self.home), told)
                self.assertEqual(json.loads(self.settings_path.read_text())['refresh'], {'stale_after_hours': value})

    def test_a_project_that_cannot_be_used_is_told_and_stops_nothing(self) -> None:
        self.configure({'slug': 'Bad Name', 'roots': ['/x']})
        self.assertIn('The project Bad Name', install(self.home))


class StoreTests(InstallTests):
    def old_store(self) -> Path:
        """A store as 0.3 left it. It ended every decision half a year after it was saved, unless an earlier day was given."""
        store, now = Store(Settings(self.settings_path)), time.time()
        rows = {'decision': ('decision', None, 0), 'freeze': ('decision', now + 100, 0), 'lesson': ('lesson', None, 0), 'review': ('preference', 0, now + 50),
                'overdue': ('preference', 0, now - 50), 'ended': ('lesson', now - 100, 0)}
        for key in rows:
            store.save('my-app', key, f'The {key}.', 'x', 'run-1')
        with sqlite3.connect(store.database) as connection:
            for key, (kind, expires, review) in rows.items():
                payload = json.loads(connection.execute('SELECT payload FROM memory WHERE key=?', (key,)).fetchone()[0])
                expires = payload['updated'] + 180 * 86400 if expires is None else expires
                connection.execute('UPDATE memory SET expires=?, payload=? WHERE key=?', (expires, json.dumps({**payload, 'kind': kind, 'expires': expires, 'review_after': review}), key))
            connection.executescript('CREATE TABLE outbox (x); CREATE TABLE cooldown (x);')
        connection.close()
        return store.database

    def test_a_decision_holds_until_the_user_takes_it_back(self) -> None:
        database = self.old_store()
        said = install(self.home)
        lines = {line.key: line.expires for line in Store(Settings(self.settings_path)).lines()}
        # A line that was due for a review stays too, and one that was saved for some days still ends.
        self.assertEqual({key for key, expires in lines.items() if not expires}, {'decision', 'review', 'overdue'})
        self.assertEqual({key for key, expires in lines.items() if expires}, {'freeze', 'lesson'})
        with sqlite3.connect(database) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM sqlite_master WHERE name IN ('outbox', 'cooldown')").fetchone()[0], 0)
        connection.close()
        with sqlite3.connect(Path(said.rsplit(' ', 1)[1]) / 'state.sqlite3') as copy:
            self.assertEqual(copy.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
        copy.close()
        self.assertEqual(install(self.home), 'Already installed. Nothing changed.')

    def test_copies_of_saved_decisions_leave_the_inbox_and_nothing_else_does(self) -> None:
        store = Store(Settings(self.settings_path))
        store.save('my-app', 'deploy', 'Deploy with make ship.', 'x', 'run-1')
        marks = [install_local.digest('my-app' + key + text) for key, text in (('deploy', 'Deploy with make ship.'), ('left', 'A decision that left the store.'))]
        inbox = self.write(self.notes / 'inbox.md', f'# Inbox\n\nMy own line.\n- Deploy with make ship. <!-- agent-memory:{marks[0]} -->\n- A decision that left the store. <!-- agent-memory:{marks[1]} -->\n')
        install(self.home)
        self.assertEqual(inbox.read_text(), f'# Inbox\n\nMy own line.\n- A decision that left the store. <!-- agent-memory:{marks[1]} -->\n')
        self.assertEqual(install(self.home), 'Already installed. Nothing changed.')


class RefreshFolderTests(InstallTests):
    def test_it_is_complete_where_the_refresh_is_on_and_gone_where_it_was_never_used(self) -> None:
        folder = self.home / '.context-refresh'
        self.configure(refresh={'enabled': True, 'project': 'my-app'})
        self.write(folder / 'prompt.md', 'Mine.')
        install(self.home)
        self.assertEqual((folder / 'prompt.md').read_text(), 'Mine.')
        self.assertTrue((folder / 'agents/slack.md').is_file())
        script = (folder / 'refresh.sh').read_text()
        self.assertIn(f'{self.runtime}/addons/refresh/refresh_context.py', script)
        # Off, and with files that are still as Glow Up wrote them.
        (folder / 'prompt.md').write_text((install_local.TEMPLATES / 'refresh-prompt.md').read_text())
        self.configure()
        install(self.home)
        self.assertFalse(folder.exists())


if __name__ == '__main__':
    unittest.main()

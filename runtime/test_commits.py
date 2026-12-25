"""What the guard finds in a commit of what is staged."""

import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import commits
import guard
from test_support import PASSAGE, TOKEN, Sandbox, git

WORDS, CREDENTIAL = 'a passage from', 'an access token'


class CommitTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.write(self.context / 'note.md', PASSAGE)
        for name in ('tracked.md', 'folder/inner.md'):
            self.write(self.app / name, 'My own notes.\n')
        self.commit_all('Start')
        self.message = self.write(self.home / 'message.txt', 'docs: notes\n')
        self.there = f'git -C {self.app} commit'

    def commit_all(self, message: str, place: Path | None = None) -> None:
        git(place or self.app, 'add', '-A')
        git(place or self.app, 'commit', '-qm', message)

    def stage(self, name: str, text: str = PASSAGE) -> None:
        self.write(self.app / name, text)
        git(self.app, 'add', '--', f':(top,literal){name}')

    def answer(self, command: object, cwd: Path | None = None, tool: str = 'Bash') -> tuple[str, str]:
        return guard.decide(self.settings_path, cwd or self.app, tool, {'command': command}, Path('/opt/glow-up'))

    def assert_stopped(self, reason: str, *commands: object, cwd: Path | None = None) -> None:
        for command in commands:
            with self.subTest(command=command):
                verdict, said = self.answer(command, cwd)
                self.assertEqual(verdict, 'deny')
                self.assertIn(reason, said)
                self.assertNotIn('madeup001', said)

    def assert_goes(self, *commands: object, cwd: Path | None = None) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.answer(command, cwd), ('', ''))


class StagedTests(CommitTests):
    def test_it_is_checked_from_every_folder(self) -> None:
        folder = self.app / 'folder'
        for name in ('fresh.md', 'folder/fresh.md', 'tracked.md', ':note.md'):
            self.stage(name)
            with self.subTest(name=name):
                self.assert_stopped(f'{WORDS} note.md, which is private, in {name}', 'git commit -m Public', 'git commit', 'git -C folder commit -m Public', 'cd folder && git commit -m Public')
                self.assert_stopped(WORDS, 'git commit -m Public', 'cd .. && git commit -m Public', cwd=folder)
                self.assert_stopped(WORDS, self.there, 'cd code/my-app && git commit -m Public', 'git -C code/my-app commit -m Public', cwd=self.home)
            git(self.app, 'reset', '-q', '--hard')
            (self.app / name).unlink(missing_ok=not name.startswith('tracked'))
            git(self.app, 'checkout', '-q', '--', '.')
        self.stage('settings.py', f'KEY = "{TOKEN}"\n')
        self.assert_stopped(f'{CREDENTIAL} in settings.py', 'git commit -m Public')

    def test_every_shell_tool_and_form_is_checked(self) -> None:
        self.stage('fresh.md')
        for tool, command in (('Monitor', 'git commit -m Public'), ('shell', ['bash', '-lc', 'git commit -m Public']), ('shell', ['git', 'commit', '-m', 'Public']), ('shell', ['/usr/bin/git', 'commit', '-m', 'Public']),
                              ('mcp__terminal__local_shell', 'git commit -m Public')):
            with self.subTest(tool=tool, command=command):
                self.assertEqual(self.answer(command, tool=tool)[0], 'deny')

    def test_text_that_the_last_commit_holds_is_not_new(self) -> None:
        self.write(self.app / 'tracked.md', f'{PASSAGE}\n{TOKEN}\n')
        self.commit_all('Holds the words')
        self.stage('tracked.md', f'{PASSAGE}\n{TOKEN}\nOne more line of my own.\n')
        self.assert_goes('git commit -m Public', 'git commit -am Public')
        self.stage('folder/copy.md', f'My own line.\n{PASSAGE}\nAnd {TOKEN}\n')
        self.assert_goes('git commit -m Public')
        self.assert_goes('git commit -m Public', cwd=self.app / 'folder')
        # Text that moves from one file to another, and a file with a new name.
        git(self.app, 'mv', 'tracked.md', 'moved.md')
        self.assert_goes('git commit -m Public', 'git add -A && git commit -m Public')

    def test_the_other_side_of_a_merge_is_not_new(self) -> None:
        git(self.app, 'checkout', '-qb', 'side')
        self.write(self.app / 'side.md', PASSAGE)
        self.commit_all('Side')
        git(self.app, 'checkout', '-q', 'main')
        self.write(self.app / 'tracked.md', 'Other notes.\n')
        self.commit_all('Main')
        git(self.app, 'merge', '-q', '--no-commit', '--no-ff', 'side')
        self.assert_goes('git commit -m Merge', 'git merge --continue')
        self.stage('fresh.md', TOKEN)
        self.assert_stopped(CREDENTIAL, 'git commit -m Merge', 'git merge --continue')

    def test_a_conflict_that_keeps_the_lines_of_both_sides(self) -> None:
        for branch, line in (('side', 'Side.'), ('main', f'Use {TOKEN} here.\n{PASSAGE}')):
            git(self.app, 'checkout', '-q', *(['-b'] if branch == 'side' else []), branch)
            self.write(self.app / 'tracked.md', f'My own notes.\n{line}\n')
            self.commit_all(branch)
        git(self.app, 'checkout', '-q', 'side')
        with self.assertRaisesRegex(AssertionError, 'git'):
            git(self.app, 'merge', '-q', 'main')
        both = f'My own notes.\nSide.\nUse {TOKEN} here.\n{PASSAGE}\n'
        self.write(self.app / 'tracked.md', both)
        self.assert_goes('git add tracked.md && git commit --no-edit', 'git add -A && git merge --continue', 'git commit -am Merge')
        self.write(self.app / 'tracked.md', both + TOKEN.replace('a1', 'z9'))
        self.assert_stopped(CREDENTIAL, 'git add tracked.md && git commit --no-edit', 'git commit -am Merge')

    def test_going_on_with_a_merge_rebase_or_pick_checks_what_is_staged(self) -> None:
        ways = ('git merge --continue', 'git rebase --continue', 'git cherry-pick --continue', 'git revert --continue', 'git am --continue', 'git rebase --continue 2>&1', 'GIT_EDITOR=true git rebase --continue',
                'git -c core.editor=true rebase --continue', f'git -C {self.app} rebase --continue', 'cd folder && git rebase --continue')
        self.write(self.app / 'folder/inner.md', PASSAGE)
        self.assert_goes(*ways)
        self.assert_stopped(WORDS, 'git add -A && git rebase --continue')
        self.stage('fresh.md')
        self.assert_stopped(WORDS, *ways)
        self.assert_goes('git rebase --abort', 'git rebase --skip', 'git merge side', 'git branch --contains main')

    def test_what_git_replace_shows_is_not_what_is_committed(self) -> None:
        self.stage('plain.md', 'My own notes, shown in place of the staged ones.\n')
        self.stage('fresh.md')
        git(self.app, 'replace', git(self.app, 'rev-parse', ':fresh.md'), git(self.app, 'rev-parse', ':plain.md'))
        self.assert_stopped(WORDS, 'git commit -m Public')

    def test_a_last_commit_swapped_with_git_replace_makes_nothing_old(self) -> None:
        self.stage('tracked.md')
        git(self.app, 'replace', git(self.app, 'rev-parse', 'HEAD:tracked.md'), git(self.app, 'rev-parse', ':tracked.md'))
        self.assert_stopped(WORDS, 'git commit -m Public')
        other = git(self.app, 'commit-tree', git(self.app, 'write-tree'), '-m', 'Other')
        git(self.app, 'replace', 'HEAD', other)
        self.assert_stopped(WORDS, 'git commit --allow-empty -m Public')

    def test_the_settings_of_a_repository_change_nothing(self) -> None:
        for name, value in (('diff.external', '/usr/bin/true'), ('diff.noprefix', 'true'), ('diff.mnemonicPrefix', 'true'), ('color.ui', 'always'), ('core.pager', 'false'), ('diff.context', '10')):
            git(self.app, 'config', name, value)
        self.write(self.app / '.gitattributes', '*.md -diff\n*.txt diff=hidden\n')
        git(self.app, 'config', 'diff.hidden.textconv', '/usr/bin/true')
        self.stage('fresh.txt')
        self.assert_stopped(f'{WORDS} note.md, which is private, in fresh.txt', 'git commit -m Public')

    def test_a_repository_whose_files_lie_elsewhere(self) -> None:
        self.stage('fresh.md')
        (self.home / 'elsewhere').mkdir()
        git(self.app, 'config', 'core.worktree', self.home / 'elsewhere')
        self.assert_stopped(WORDS, 'git commit -m Public', self.there + ' -m Public', 'cd folder && git commit -m Public')

    def test_a_link_adds_the_path_it_leads_to(self) -> None:
        # Git stores that path, and nothing of the file or folder.
        for target in (self.context / 'note.md', self.context, 'missing.md'):
            (self.app / 'link.md').symlink_to(target)
            self.assert_goes('git add -A && git commit -m Public')
            git(self.app, 'add', 'link.md')
            self.assert_goes('git commit -m Public')
            git(self.app, 'rm', '-qf', 'link.md')

    def test_a_nested_repository_adds_only_the_commit_it_is_on(self) -> None:
        nested = self.app / 'nested'
        self.write(nested / 'inner.md', PASSAGE)
        git(nested, 'init', '-q')
        self.commit_all('Inside', nested)
        self.write(self.app / 'new.md', 'My own notes.\n')
        self.assert_goes('git add new.md && git commit -m Public', 'git add -A && git commit -m Public')
        self.commit_all('Pointer')
        self.write(nested / 'inner.md', f'{PASSAGE}\nOne more line.\n')
        self.commit_all('Moved', nested)
        self.assert_goes('git commit -a -m Public', 'git add -A && git commit -m Public')
        shutil.rmtree(nested)
        self.write(nested, PASSAGE)
        self.assert_stopped(WORDS, 'git commit -a -m Public', 'git add -A && git commit -m Public')

    def test_many_files_start_git_no_more_often_than_a_few(self) -> None:
        # One start for each file would take a large commit past the client's limit.
        def starts() -> int:
            with patch('commits.subprocess.Popen', side_effect=subprocess.Popen) as started:
                self.assert_goes('git add -A && git commit -m Public')
            return started.call_count

        self.stage('page.md', 'My own page.\n')
        few = starts()
        for number in range(60):
            self.stage(f'page{number}.md', f'My own page {number}.\n')
            self.write(self.app / f'new{number}.md', f'My own new page {number}.\n')
        self.assertEqual(starts(), few)
        self.assertLess(few, 9)

    def test_more_than_there_is_time_or_room_for_goes_on_and_is_told(self) -> None:
        self.stage('large.md', 'My own notes.\n' * 1000)
        with patch('commits.MAX_DIFF', 3000):
            for command in ('git commit -m Public', 'git add -A && git commit -m Public'):
                verdict, said = self.answer(command)
                self.assertEqual(verdict, '')
                self.assertIn('more than Glow Up can check in time', said)
        with patch('commits.GIT_SECONDS', 0.05), patch('commits.READ', ('sleep', '5', ';')):
            self.assertEqual(self.answer('git commit -m Public'), ('', ''))

    def test_a_folder_named_with_an_at_sign_is_the_one_checked(self) -> None:
        other = self.home / '@repo'
        self.write(other / 'fresh.md', PASSAGE)
        git(other, 'init', '-q')
        git(other, 'add', '-A')
        self.assert_stopped(WORDS, 'git -C @repo commit -m Public', 'git -C@repo commit -m Public', cwd=self.home)


class ReadingTests(unittest.TestCase):
    def test_a_diff_by_what_each_file_gains(self) -> None:
        diff = 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1,2 @@\n-old\n+new\n+++ plus\ndiff --git a/y b/y\n--- /dev/null\n+++ b/y\n@@ -0,0 +1 @@\n+only\n'
        gained, lost = commits.changes(diff)
        self.assertEqual(gained['y'], ['only'])
        self.assertIn('new', gained['x'])
        self.assertEqual(lost, ['old'])


if __name__ == '__main__':
    unittest.main()

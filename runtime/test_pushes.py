"""What the guard finds in the commits of a push, and where a repository of private notes may go."""

import subprocess
import unittest
from unittest.mock import patch

from test_commits import CREDENTIAL, WORDS, CommitTests
from test_support import PASSAGE, TOKEN, git


class PushTests(CommitTests):
    def setUp(self) -> None:
        super().setUp()
        self.remote = self.home / 'remote.git'
        git(self.home, 'init', '-q', '--bare', self.remote)
        git(self.app, 'remote', 'add', 'origin', self.remote)
        git(self.app, 'push', '-qu', 'origin', 'main')

    def test_the_commits_that_it_would_send_are_checked(self) -> None:
        ways = ('git push', 'git push origin main', 'git push -u origin HEAD', 'git push origin "$BRANCH"', 'git push origin HEAD:refs/heads/$X --force-with-lease', 'git push origin release/{1,2}', 'cd folder; git push',
                'git push 2>&1 | tail -3', 'git status && git push', 'git push && git status', 'git \\\npush', 'X=1 make && git push 2>/dev/null || echo "exit $?"', 'git push && gh pr create --title x --body y',
                'gh repo create x --private --source=. --push', '/usr/bin/git --no-pager push', 'git stash push -m mine; git push', "git tag -a v1 -m 'Notes on git push' && git push --tags", ['git', 'push'])
        self.write(self.app / 'tracked.md', 'My own notes, with one more line.\n')
        self.commit_all('My own')
        # What is staged or on disk is not sent.
        self.stage('fresh.md')
        self.write(self.app / 'scratch.md', TOKEN)
        self.assert_goes(*ways)
        self.commit_all('Holds the words')
        self.assert_stopped('A commit that this push would send adds', *ways)
        # A later commit takes the text away, and the push still sends the one that holds it.
        git(self.app, 'rm', '-q', 'fresh.md', 'scratch.md')
        self.commit_all('Without them')
        self.assert_stopped('A commit that this push would send adds', *ways)

    def test_what_else_the_call_says_hides_no_commit(self) -> None:
        self.write(self.app / 'fresh.md', PASSAGE)
        self.commit_all('Holds the words')
        self.assert_stopped(WORDS, 'git log --oneline @{u}..HEAD && git push', 'git log origin/main..HEAD; git push', 'ls .. && git push', 'git diff --stat HEAD.. ; git push', 'git diff ^HEAD; git push', 'git show HEAD^! | cat; git push',
                            'git rev-list --not HEAD; git push', 'git push origin HEAD:main', 'git push origin HEAD~0:main')
        git(self.app, 'checkout', '-qb', 'new')
        self.assert_stopped(WORDS, 'git rev-parse --abbrev-ref @{u} 2>/dev/null || git push -u origin HEAD', 'git fetch origin && git merge @{u}; git push -u origin new')

    def test_a_commit_that_it_names_by_its_number(self) -> None:
        git(self.app, 'checkout', '-qb', 'side')
        self.write(self.app / 'fresh.md', PASSAGE)
        self.commit_all('Holds the words')
        number = git(self.app, 'rev-parse', 'HEAD')
        git(self.app, 'checkout', '-q', 'main')
        self.assert_stopped(WORDS, f'git push origin {number}:refs/heads/x', f'git push origin {number[:9]}:refs/heads/x', 'git checkout side && git push', 'git push origin side~0:x', 'git push origin refs/heads/side')
        self.assert_goes('git push origin deadbeef99:refs/heads/x', 'git log --all && git push', 'git branch --all; git push', 'git fetch --tags && git push')

    def test_a_command_that_only_holds_the_word_push(self) -> None:
        self.write(self.app / 'fresh.md', PASSAGE)
        self.commit_all('Holds the words')
        self.assert_goes('git stash push -m mine', 'git config push.autoSetupRemote true', 'git config --global push.default current', 'git log --grep push', 'git stash push -- tracked.md && git status', 'git help push', 'git commit-graph write')
        self.assert_stopped(WORDS, 'git subtree push --prefix folder origin pages', 'git lfs push origin main', "git -c core.sshCommand='ssh -i key; x' push", 'git -c a.b="c d" --no-pager push', 'git -C . push')

    def test_commits_that_git_cannot_read_are_told(self) -> None:
        self.write(self.app / 'fresh.md', 'My own notes, and more of them.\n')
        self.commit_all('My own')
        number = git(self.app, 'rev-parse', 'HEAD:fresh.md')
        (self.app / '.git/objects' / number[:2] / number[2:]).unlink()
        verdict, said = self.answer('git push')
        self.assertEqual(verdict, '')
        self.assertIn('Git could not show every commit that this push would send', said)

    def test_a_repository_without_a_commit(self) -> None:
        new = self.repository('new')
        self.assert_goes('git push', 'git push -u origin main', cwd=new)

    def test_a_merge_that_keeps_the_lines_of_both_sides(self) -> None:
        git(self.app, 'checkout', '-qb', 'side')
        self.write(self.app / 'tracked.md', 'My own notes.\nSide.\n')
        self.commit_all('Side')
        git(self.app, 'checkout', '-q', 'main')
        self.write(self.app / 'tracked.md', f'My own notes.\nUse {TOKEN} here.\n{PASSAGE}\n')
        self.commit_all('Main')
        git(self.app, 'push', '-q')
        git(self.app, 'checkout', '-q', 'side')
        with self.assertRaisesRegex(AssertionError, 'git'):
            git(self.app, 'merge', '-q', 'main')
        self.write(self.app / 'tracked.md', f'My own notes.\nSide.\nUse {TOKEN} here.\n{PASSAGE}\n')
        self.commit_all('Merge')
        self.assert_goes('git push -u origin side')
        self.write(self.app / 'fresh.md', TOKEN.replace('a1', 'z9'))
        self.commit_all('Another')
        self.assert_stopped(CREDENTIAL, 'git push -u origin side')

    def test_what_a_remote_holds_already_is_not_checked_again(self) -> None:
        self.write(self.app / 'fresh.md', PASSAGE)
        self.commit_all('Holds the words')
        git(self.app, 'push', '-q')
        self.write(self.app / 'copy.md', f'{PASSAGE}\nMore.\n')
        self.commit_all('A copy')
        self.assert_goes('git push')

    def test_other_branches_and_tags_that_it_names(self) -> None:
        git(self.app, 'checkout', '-qb', 'side')
        self.write(self.app / 'fresh.md', PASSAGE)
        self.commit_all('Holds the words')
        git(self.app, 'tag', 'v1')
        git(self.app, 'checkout', '-q', 'main')
        self.assert_goes('git push', 'git push origin main')
        self.assert_stopped(WORDS, 'git push origin side', 'git push origin +side:main', 'git push origin side:refs/heads/x', 'git push origin main side', 'git push --all', 'git push --mirror', 'git push origin v1', 'git push --tags')

    def test_the_message_of_a_commit(self) -> None:
        self.write(self.app / 'tracked.md', 'My own notes, with one more line.\n')
        self.commit_all(f'Notes\n\n{PASSAGE}')
        self.assert_stopped('The message of a commit that this push would send', 'git push')
        git(self.app, 'commit', '-q', '--amend', '-m', f'Use {TOKEN}')
        self.assert_stopped('The message of a commit that this push would send', 'git push')
        git(self.app, 'commit', '-q', '--amend', '-m', 'Notes')
        self.assert_goes('git push')

    def test_a_merge_that_adds_text_of_its_own(self) -> None:
        git(self.app, 'checkout', '-qb', 'side')
        self.write(self.app / 'side.md', 'Side.\n')
        self.commit_all('Side')
        git(self.app, 'checkout', '-q', 'main')
        git(self.app, 'merge', '-q', '--no-commit', '--no-ff', 'side')
        self.stage('side.md')
        git(self.app, 'commit', '-qm', 'Merge')
        self.assert_stopped(WORDS, 'git push')

    def test_a_folder_that_is_no_repository(self) -> None:
        self.assert_goes('git push', 'git commit -m x', cwd=self.home)


class PrivateRepositoryTests(CommitTests):
    """A repository in the private folders may hold the notes, and go to a private repository on GitHub."""

    def setUp(self) -> None:
        super().setUp()
        git(self.context, 'init', '-q', '-b', 'main')
        git(self.context, 'remote', 'add', 'origin', 'git@github.com:example/private-notes.git')
        self.seen: list[list[str]] = []
        self.visible = 'true'
        run = subprocess.run

        def confirmed(words: list[str], **options: object) -> subprocess.CompletedProcess:
            if words[0] != 'gh':
                return run(words, **options)
            self.seen.append(words)
            return subprocess.CompletedProcess(words, 0 if self.visible else 1, f'{self.visible}\n', '')

        started = patch('commits.subprocess.run', side_effect=confirmed)
        started.start()
        self.addCleanup(started.stop)

    def test_it_takes_the_notes_and_no_credential(self) -> None:
        self.assert_goes('git add -A && git commit -m Private', cwd=self.context)
        self.commit_all('Notes', self.context)
        self.assert_goes('git push', 'git push -u origin main', cwd=self.context)
        self.assertEqual(self.seen[0][-3:], ['repos/example/private-notes', '--jq', '.private'])
        self.write(self.context / 'current.md', TOKEN)
        self.assert_stopped(CREDENTIAL, 'git add -A && git commit -m Private', cwd=self.context)
        self.commit_all('Holds one', self.context)
        self.assert_stopped(CREDENTIAL, 'git push', cwd=self.context)

    def test_it_goes_only_where_it_stays_private(self) -> None:
        self.commit_all('Notes', self.context)
        refused = 'may go only to a GitHub repository that `gh` confirms is private'
        for self.visible in ('false', '', 'invalid'):
            self.assert_stopped(refused, 'git push', cwd=self.context)
        self.visible = 'true'
        self.assert_stopped(refused, 'git push https://example.invalid/public-notes.git main', 'git push git@example.invalid:x/y.git', cwd=self.context)
        git(self.context, 'remote', 'set-url', '--push', 'origin', 'https://example.invalid/public-notes.git')
        self.assert_stopped(refused, 'git push', cwd=self.context)
        self.assert_stopped(refused, f'git -C {self.context} push', f'cd {self.context} && git push')

    def test_a_private_folder_of_another_repository_is_not_one(self) -> None:
        self.configure(project={'privacy_roots': [str(self.app / 'folder')]})
        self.stage('folder/fresh.md')
        self.assert_stopped(WORDS, 'git commit -m Public')
        self.assert_stopped(WORDS, 'git commit -m Public', cwd=self.app / 'folder')

    def test_a_worktree_of_it_that_lies_elsewhere_is_not_one(self) -> None:
        self.commit_all('Notes', self.context)
        tree = self.home / 'tree'
        git(self.context, 'worktree', 'add', '-qb', 'side', tree)
        self.write(tree / 'more.md', f'More.\n{PASSAGE}\n')
        self.write(self.context / 'fresh.md', 'other words ' * 40)
        self.write(tree / 'fresh.md', 'other words ' * 40)
        self.assert_stopped(WORDS, 'git add -A && git commit -m Private', cwd=tree)


if __name__ == '__main__':
    unittest.main()

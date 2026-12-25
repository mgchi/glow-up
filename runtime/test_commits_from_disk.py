"""What the guard finds in the files that a command stages before it commits."""

import unittest
from unittest.mock import patch

import commits
from test_commits import CREDENTIAL, WORDS, CommitTests
from test_support import PASSAGE, TOKEN


class UnstagedTests(CommitTests):
    def test_a_commit_that_stages_on_its_own_takes_changed_files(self) -> None:
        self.write(self.app / 'tracked.md', PASSAGE)
        self.assert_stopped(WORDS, 'git commit -a -m Public', 'git commit -am Public', 'git commit -m Public &>/dev/null -a', 'git commit -m Public 2>&1 -a', 'git commit -m Public >&2 -a', 'git commit -m Public -a 2>&1',
                            '(git commit -am Public) && git push', 'git commit --allow-empty -m First && (git commit -am Public)', 'git commit --allow-empty -m First && ((/usr/bin/git commit -am Public))',
                            'cat <(git commit -am Public) && git push', 'git push origin $(git commit -am Public)', 'command git commit -am Public', ['git', 'commit', '-am', 'Public'], ['git', 'commit', '-m', 'git push later', '-a'])
        # From another folder, so that the file reaches the guard only through what the commit takes.
        self.assert_stopped(WORDS, *(f'{self.there} {options}' for options in (
            f'--all -F {self.message}', '-qam Public', '-qa --amend --no-edit', '--amend -a --no-edit', '-m Public tracked.md', '-m Public -- tracked.md', '-i tracked.md -m Public', '--only tracked.md -m Public')), cwd=self.home)

    def test_a_commit_of_what_is_staged_leaves_other_files_alone(self) -> None:
        self.write(self.app / 'tracked.md', PASSAGE)
        self.write(self.app / 'scratch.md', PASSAGE)
        self.assert_goes('git commit -m Public', f'{self.there} -F {self.message}', 'git commit --amend --no-edit', 'git commit -q -m Public --no-verify', 'git commit --message=Public --date=now', 'git commit -m Public && git push',
                         'git commit -m Public; git status', 'git push && git commit -m Public', 'git commit -m Public 2>&1', 'git commit -m Public 2>&1 | tail -3', 'git commit -m Public >/dev/null 2>&1', 'git commit -m Public &> /dev/null',
                         'git commit -m Public 2>/dev/null < /dev/null', 'git commit -m Public \t >/dev/null' + ' ' * 12 + '2>&1', 'git commit -qm Public', 'git commit -nqsm Public', 'git commit -vmPublic', 'git commit -mamend',
                         f'{self.there} -qF {self.message}', 'git add folder && git commit -m Public', 'git add folder/inner.md && git commit -m Public', ['bash', '-lc', 'git commit -m Public'])

    def test_a_commit_that_stages_on_its_own_leaves_new_files_alone(self) -> None:
        self.write(self.app / 'scratch.md', PASSAGE)
        self.write(self.app / 'tracked.md', 'My own notes, with one more line.\n')
        self.assert_goes('git commit -a -m Public', 'git commit -m Public tracked.md', 'git add tracked.md && git commit -m Public')

    def test_a_commit_after_an_add_takes_new_and_changed_files(self) -> None:
        self.write(self.app / 'scratch.md', PASSAGE)
        everything = ('git add -A && git commit -m Public', 'git add . ; git commit -m Public', 'git add -A\ngit commit -m Public', 'git add scratch.md && git commit -m Public && git push', '(git add -A; git commit -m Public)',
                      'until git commit -m Public; do git add -A; done', 'git stage scratch.md && git commit -m Public', 'git add *.md && git commit -m Public', 'git add "$FILE" && git commit -m Public',
                      'git add {scratch,tracked}.md && git commit -m Public', f'cd {self.app} && git add -A && git commit -m Public', f'git -C {self.app} add -A && {self.there} -m Public', f'git add {self.app}/scratch.md && git commit -m Public')
        self.assert_stopped(f'{WORDS} note.md, which is private, in scratch.md', *everything)
        self.assert_stopped(WORDS, 'cd code/my-app && git add -A && git commit -m Public', cwd=self.home)
        (self.app / 'scratch.md').unlink()
        self.assert_goes(*everything)
        self.write(self.app / 'tracked.md', PASSAGE)
        self.assert_stopped(WORDS, 'git add -u && git commit -m Public', *everything[:3])

    def test_a_message_says_nothing_about_the_files_that_a_commit_takes(self) -> None:
        self.write(self.app / '.env', TOKEN)
        self.write(self.app / 'tracked.md', PASSAGE)
        messages = (EverydayTests.MESSAGE, '":bug: Fix the login page"', '"Fix {a,b} and $HOME"', "'Run `make`, or $(make ship)'", '"$MESSAGE"', '"$(cat message.txt)"', '"Fix it" -m "Not {1..3}"')
        for message in messages:
            self.assert_goes(f'git commit -m {message}', f'git add folder/inner.md && git commit -m {message}', f'git add folder && git commit --message={message} && git push')
            self.assert_stopped(WORDS, f'git commit -am {message}', f'git add -u && git commit -m {message}', f'git add folder tracked.md && git commit -m {message}')
            self.assert_stopped(f'{CREDENTIAL} in .env. Leave that file out', f'git add .env && git commit -m {message}')
        self.assert_goes("git commit -F - <<'EOF'\nRun git add -A, then `git commit`:\ngit add -A\nEOF", "cat > folder/inner.md <<'EOF'\nCosts $5.\nEOF\ngit add folder/inner.md && git commit -m Public",
                         'python3 tracked.md && git add folder && git commit -m Public', 'cat .env | head -1; git commit -m Public', 'echo $HOME && git add folder/inner.md && git commit -m Public')

    def test_a_folder_with_the_name_of_a_command_is_not_taken_by_it(self) -> None:
        for name in ('git', 'add', 'commit'):
            self.write(self.app / name / 'config', 'My own settings.\n')
        self.commit_all('Settings of my programs')
        for name in ('git', 'add', 'commit'):
            self.write(self.app / name / 'config', PASSAGE)
            self.write(self.app / name / 'new.env', TOKEN)
        self.assert_goes('git commit -m Public', 'git add folder && git commit -m Public', '/usr/bin/git add folder && /usr/bin/git commit -m Public', 'git add; git commit -m Public')
        self.assert_stopped(WORDS, 'git add folder git/config && git commit -m Public', 'git commit -m Public add commit/config', 'git add commit/config && git commit -m Public')

    def test_every_way_to_name_the_files_of_an_add(self) -> None:
        self.write(self.app / '.env', TOKEN)
        self.assert_stopped(CREDENTIAL, *(f'{ways} && git commit -m Public' for ways in (
            'git add ~/code/my-app/.env', 'git add $FILES', 'git add $(git ls-files -o)', 'git ls-files -o | xargs git add', 'git add {.env,folder}', 'for name in .env x; do git add "$name"; done',
            'git add --pathspec-from-file=list.txt', 'find . -type f -exec git add {} +', "find . -name '.e*' -exec git add {} \\;", 'git add -u && git add .env')), "bash <<'EOF'\ngit add -A\nEOF\ngit commit -m Public")

    def test_only_the_files_that_an_add_takes_where_it_runs(self) -> None:
        self.write(self.app / 'scratch.txt', f'KEY={TOKEN}\n')
        self.write(self.app / 'packages/ui/page.md', 'My own page.\n')
        self.repository('site')
        self.write(self.home / 'code/site/page.md', 'My own page.\n')
        for ways in ('cd packages/ui && git add . && git commit -m Public', 'cd ../site && git add -A && git commit -m Public', 'cd ../site; git add -A; git commit -m Public', 'git -C ../site add -A && git -C ../site commit -m Public',
                     'git -C packages/ui add . && git commit -m Public', '(cd ../site && git add -A && git commit -m Public)', 'pushd ../site && git add -A && git commit -m Public'):
            self.assert_goes(ways)
        self.assert_stopped(CREDENTIAL, '(cd packages/ui && make) && git add . && git commit -m Public', 'cd packages/ui && make; cd ../.. && git add . && git commit -m Public', 'pushd ../site; popd; git add . && git commit -m Public',
                            'cd packages/ui && git add -A && git commit -m Public', 'cd ../site && git pull; cd - && git add -A && git commit -m Public', 'cd "$SOMEWHERE" && git add -A && git commit -m Public')
        self.write(self.home / 'code/site/page.md', PASSAGE)
        self.assert_stopped(f'{WORDS} note.md, which is private, in page.md', 'cd ../site && git add -A && git commit -m Public', 'cd packages/ui && cd ../../../site && git add . && git commit -m Public')

    def test_a_repository_that_an_option_names(self) -> None:
        self.write(self.app / 'tracked.md', PASSAGE)
        ways = ('git --git-dir=code/my-app/.git --work-tree=code/my-app commit -am Public', f'git --git-dir {self.app}/.git --work-tree {self.app} commit -am Public', 'git -C code --git-dir=my-app/.git --work-tree=my-app commit -am Public')
        self.assert_stopped(WORDS, *ways, cwd=self.home)
        self.write(self.app / 'tracked.md', 'My own notes, with one more line.\n')
        self.assert_goes(*ways, cwd=self.home)

    def test_a_value_for_a_test_is_not_in_the_commit_that_follows(self) -> None:
        self.assert_goes(f'SECRET_KEY={TOKEN} pytest -q && git add folder && git commit -m Public', f"API={TOKEN} make 2>&1 | tail -3; git commit -m 'docs: notes' && git push")

    def test_text_that_the_last_commit_holds_is_not_new_on_disk(self) -> None:
        self.write(self.app / 'tracked.md', PASSAGE)
        self.commit_all('Holds the words')
        self.write(self.app / 'tracked.md', f'{PASSAGE}\nOne more line of my own.\n')
        self.write(self.app / 'folder/copy.md', PASSAGE)
        self.assert_goes('git commit -a -m Public', 'git add -A && git commit -m Public')

    def test_a_pattern_stands_for_whatever_file_is_there(self) -> None:
        taking = ('git commit -m Public *.md', 'git commit -m Public -- track?d.md', 'git commit -m Public {tracked,folder/inner}.md', 'git add {tracked,note}.* && git commit -m Public && git push', 'git add *.txt *.md && git commit -m Public')
        self.write(self.app / 'tracked.md', 'My own notes, with one more line.\n')
        self.assert_goes(*taking)
        self.write(self.app / 'tracked.md', PASSAGE)
        self.assert_stopped(WORDS, *taking)
        self.assert_goes('git commit --fixup HEAD^', 'git commit -C HEAD@{1}', 'git commit --fixup=HEAD^', 'git commit -m fix#12')

    def test_an_ignored_file_is_taken_only_by_force(self) -> None:
        self.write(self.app / '.gitignore', 'aside/\n')
        self.write(self.app / 'aside/note.md', PASSAGE)
        self.assert_goes('git add -A && git commit -m Public')
        self.assert_stopped(WORDS, 'git add -f aside && git commit -m Public', 'git add --force aside; git commit -m Public', 'git stage --force aside/note.md && git commit -m Public')
        copy = self.write(self.home / 'copy.md', PASSAGE)
        for write in (f"echo '{PASSAGE}' > aside/more.md", f'cp {copy} aside/more.md', f"mkdir -p aside/x y && echo '{PASSAGE}' > 'aside/x/two words.md'"):
            self.assert_goes(f'{write}; git add -A && git commit -m Public', f'{write}; git add -f folder; git add -A && git commit -m Public')
            self.assert_stopped(WORDS, f'{write}; git add -f aside && git commit -m Public', f"{write}; echo '{PASSAGE}' > beside.md; git add -A && git commit -m Public")

    def test_a_repository_that_the_call_makes(self) -> None:
        new = self.home / 'new'
        self.write(new / 'notes.md', 'My own notes.\n')
        self.write(new / 'ignored.log', PASSAGE)
        self.write(new / '.gitignore', '*.log\n')
        ways = ('git init -q && git add . && git commit -m Public', 'git init && git add -A && git commit -qm Public && gh repo create x --public --source . --push', 'git init; git add notes.md; git commit -m Public')
        self.assert_goes(*ways, cwd=new)
        self.assert_goes('cd new && git init && git add -A && git commit -m Public', cwd=self.home)
        self.write(new / 'notes.md', PASSAGE)
        self.assert_stopped(f'{WORDS} note.md, which is private, in notes.md', *ways, cwd=new)
        self.assert_stopped(WORDS, 'cd new && git init && git add -A && git commit -m Public', cwd=self.home)
        self.assertEqual(sorted(path.name for path in new.iterdir()), ['.gitignore', 'ignored.log', 'notes.md'])
        # Where there is no repository, Git makes no commit.
        self.assert_goes('git add . && git commit -m Public', cwd=new)

    def test_a_repository_in_a_folder_that_the_call_makes(self) -> None:
        copy = self.write(self.home / 'copy.md', PASSAGE)
        for start in ('git clone -q ~/wiki.git ~/wiki && cd ~/wiki', 'git worktree add -q ../wiki -b wiki && cd ../wiki', 'mkdir ~/wiki && cd ~/wiki && git init -q', 'git clone -q ~/wiki.git; cd wiki'):
            for ways in ("cat > Notes.md <<'EOF'\n{}\nEOF\ngit add -A && git commit -qm Public && git push -q", "mkdir docs; echo '{}' > docs/notes.md; git add docs; git commit -m Public"):
                self.assert_stopped(WORDS, f'{start}; {ways.format(PASSAGE)}')
                self.assert_stopped(CREDENTIAL, f'{start}; {ways.format(TOKEN)}')
                self.assert_goes(f'{start}; {ways.format("My own notes.")}')
            self.assert_stopped(WORDS, f'{start} && cp {copy} . && git add -A && git commit -m Public')

    def test_what_lies_beside_a_repository_that_the_call_makes(self) -> None:
        work = self.home / 'work'
        self.write(work / 'loose.txt', TOKEN)
        for make in ('git init -q new; cd new', 'git init -q -b main new; cd new', 'mkdir new; cd new; git init -q', 'mkdir new; git -C new init -q; cd new', 'git clone -q ~/wiki.git new; cd new',
                     'git clone https://example.invalid/x/new.git; cd new', 'git clone --depth 1 git@example.invalid:x/new; cd new', 'gh repo clone x/new; cd new', 'git worktree add -b new new main; cd new'):
            self.assert_goes(f'{make}; echo mine > notes.md; git add -A; git commit -m Public', cwd=work)
            self.assert_stopped(CREDENTIAL, f'{make}; echo {TOKEN} > notes.md; git add -A; git commit -m Public', cwd=work)

    def test_a_folder_of_a_repository_that_the_call_makes(self) -> None:
        self.stage('fresh.md')
        self.write(self.app / 'more.md', TOKEN)
        self.assert_stopped(WORDS, 'mkdir docs && cd docs && git commit -m Public')
        # A repository of its own takes nothing of the one around it.
        for make in ('mkdir own && cd own && git init -q', 'git clone -q ~/wiki.git own && cd own', 'git init -q folder && cd folder', 'cd folder && git init'):
            self.assert_goes(f'{make} && echo mine > notes.md && git add -A && git commit -m Public && git push -u origin main')
            self.assert_stopped(CREDENTIAL, f'{make} && echo {TOKEN} > notes.md && git add -A && git commit -m Public')

    def test_a_repository_around_the_one_that_is_there_changes_nothing(self) -> None:
        self.stage('fresh.md')
        for make in ('git init -q ..', 'git clone -q ~/wiki.git ..', 'git worktree add -q .. -b side'):
            self.assert_stopped(WORDS, f'{make}; git commit -m Public', f'{make}; cd folder; git commit -m Public')
        # Only `init` makes one in a folder that holds files.
        self.assert_stopped(WORDS, 'git clone -q ~/wiki.git folder; cd folder; git commit -m Public', 'git worktree add folder; cd folder && git commit -m Public')
        (self.app / 'empty').mkdir()
        self.assert_goes('git clone -q ~/wiki.git empty; cd empty; git commit -m Public', 'git init -q folder; cd folder; git commit -m Public')

    def test_many_folders_that_are_not_there_ask_git_once(self) -> None:
        with patch.object(commits, 'output', side_effect=commits.output) as asked:
            self.assert_goes('\n'.join(f'cd missing{number} && git commit -m Public' for number in range(200)))
            self.assertLess(asked.call_count, 20)

    def test_a_file_is_checked_once_for_all_commits_of_a_call(self) -> None:
        self.write(self.app / 'folder/new.md', 'My own new notes.\n')
        with patch.object(commits, 'output', side_effect=commits.output) as asked:
            self.assert_goes('git add folder && git commit -m Public')
            once = asked.call_count
            self.assert_goes('; '.join(['git add folder && git commit -m Public'] * 9))
            self.assertLessEqual(asked.call_count, 2 * once)

    def test_it_says_how_to_go_on(self) -> None:
        self.write(self.app / 'folder/new.md', TOKEN)
        self.assert_stopped('in a call of its own', 'git add -A && git commit -m Public')


class EverydayTests(CommitTests):
    MESSAGE = "\"$(cat <<'EOF'\ndocs: notes\n\nIt's (two) \\\"lines\\\" for $5: run `make`.\n\nSigned-off-by: A <a@example.invalid>\nEOF\n)\""

    def commands(self) -> list[str]:
        return [f'git commit -m {self.MESSAGE}', f'git add -A && git commit -m {self.MESSAGE} && git push -u origin HEAD 2>&1 | tail -3', f"cd {self.app} && git add -A && git commit -m 'docs: notes' && git push",
                f"cd {self.app}\ngit commit -am 'docs: notes'", "git commit \\\n  -m 'docs: notes' \\\n  -m 'Two lines.'", "git commit -F - <<'EOF'\ndocs: notes\n\nIt's done.\nEOF",
                "git add folder/inner.md tracked.md && git status --short && git commit -q -m \"docs: notes\"; git log --oneline -1", "git -c user.name='A B' -c user.email=a@example.invalid commit -m Public",
                'set -e\nsource venv/bin/activate && git commit -m Public', 'if ! git diff --cached --quiet; then git commit -m Public; fi', '(cd folder && make) && git commit -m Public', 'if make; then git commit -m Public; fi; cd folder; ls',
                "for name in one two; do echo \"$name\"; done; git commit -m Public", 'git add src/alias.ts && git commit -m Public', 'git add docs/git-commit.md && git commit -m Public',
                "cat > README.md <<'EOF'\nRun `git commit`, then `git push`.\nEOF\ngit add README.md && git commit -m Public", "git commit -m '~5% faster'", "git add \"docs/My Notes\"/*.md && git commit -m Public",
                'git add app/\\(auth\\)/[id]/page.tsx && git commit -m Public', 'EDITOR=true git commit --amend', 'export EDITOR="true"; git commit --amend --no-edit', "export GIT_AUTHOR_NAME='A B'; git commit -m Public",
                'exec 2>&1; git commit -m Public', "echo 'docs: notes' | git commit -F -", "(echo 'docs: notes'; echo; cat folder/inner.md) | git commit -F -", 'git commit -F - < folder/inner.md', "git commit -F - <<< 'docs: notes'",
                'git --no-pager \\\n  commit -m Public', 'true && git \\\n commit -m Public', '/usr/bin/git --no-pager commit -m Public']

    def test_they_pass_and_are_checked(self) -> None:
        self.stage('tracked.md', 'My own notes, with one more line.\n')
        self.assert_goes(*self.commands())
        self.stage('tracked.md')
        self.assert_stopped(WORDS, *self.commands())

    def test_a_call_that_only_mentions_a_commit_passes(self) -> None:
        self.stage('tracked.md')
        self.assert_goes(
            'echo git push', "echo 'Run git commit, then git push.' | tee plan.txt", "grep -rn 'git commit' folder | sort | head -5", "rg 'git (commit|push)' folder", "git log --oneline -20 | grep -i push | sed -n '1,5p'",
            "gh pr create --title Notes --body 'Run git push after git commit.'", "gh run list --workflow 'git push checks' | head", "mkdir -p plans && cat > plans/next.md <<'EOF'\n1. git commit -m x\n2. git push $REMOTE\nEOF",
            '# git commit comes later\nmake test', "git config --get user.name && echo 'ready for git commit'", 'git status # before git push', 'git grep -n push | head', "make; grep -rn 'git push' folder 2>/dev/null",
            "if make; then echo 'then git push'; fi", "cd folder && echo 'then git push' > plan.txt", 'git clone git@example.invalid:notes/push-service.git', 'git -C ~/git/push-service status', 'python3 ~/git/push-service/run.py',
            'npm run git:push', 'ln -s ../../hooks/pre-push .git/hooks/pre-push', 'pip install git+ssh://git@example.invalid/notes/commit-tools.git', 'git status', 'ffmpeg -i clip.mov clip.mp4')


if __name__ == '__main__':
    unittest.main()

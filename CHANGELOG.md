# Changelog

Each release lists what changed for someone who uses Glow Up. `glow-up --version` prints the release you have installed.

## 0.4.0 (2026-12-25)

Over 40% of the code is gone. Glow Up answers a tool call about seven times as fast and asks for fewer steps. Your settings, notes and saved lines carry over. Restart your agent sessions now: one that began before the update still names commands that are gone.

### Changed

- When you state something that should last, your agent saves it in the same turn with one command, `glow-up remember "<your line>"`. It no longer writes files, keeps runs or gets a reminder as it stops.
- Every session starts with every line you saved. Earlier releases gave it 12 and did not say so.
- The guard lets each call pass that stays on your computer, and reads only what a call would send, commit or push. It no longer takes an example key, or one that a call signs in with, for a leak. When it stops a call, it says what it found and where.
- A repository becomes a project when its first line is saved. `glow-up project remove` takes one out.
- `glow-up ask claude`, `codex` or `both` gets a second opinion. The line `team: both` in a prompt still does. Text you pipe in goes with the question, and stopping the command ends the calls.
- The source refresh and the hand-off of long Conductor turns are add-ons now, and work as before.

### Fixed

- A saved line stays until you take it back. A new one could push out your oldest decision, and a decision ended after 180 days.
- The guard let a passage of a note in Chinese, Japanese, Korean, Thai or Hindi go, and a password or key with a name such as `DB_PASSWORD` or `JWT_SECRET`. It stops both now.
- A project folder that was replaced by a link stopped every call. It counts as the same project now.
- An install or update turned Codex hooks on for someone who had turned them off. They stay off, and the installer says how to turn them on.
- `./install` repairs a Python environment that no longer starts, and `glow-up update` shows what Git said when it cannot pull.

### Removed

- The section in `CLAUDE.md` and `AGENTS.md`, two skills, the daily cleanup job and the installed Python packages. The update takes them out, after a backup of each file of yours.
- The commands `begin`, `checkpoint`, `finish`, `review`, `collect`, `adviser`, `adapter`, `cleanup`, `cooldown` and `migrate`, topic words for lessons, and the settings that only they used.

## 0.3.7 (2026-12-23)

### Fixed

- An update moved the Glow Up hooks behind any hook that another tool had added after them. Codex approves a hook in its place in the list, so it skipped each one that moved, the disclosure guard among them, until you approved it again. An update now leaves every hook in its place. If an earlier update moved yours, approve them once more in `/hooks`.

## 0.3.6 (2026-12-23)

### Changed

- The disclosure guard reads a shell command the way bash and zsh do, and checks each commit or push in it for what that one takes. It follows commands that are chained, piped, in parentheses, in an `if` or a loop, or written over several lines, and it knows the folder a `cd` goes to. Commands like these were refused for how they were written and now pass when they hold no private text: `cd folder && git commit`, a message given as `-m "$(cat <<'EOF' ... EOF)"`, `git push origin "$BRANCH"`, `GIT_EDITOR=true git rebase --continue` and `git -c user.name=... commit`.
- A commit or push that a call only prints, searches for or describes is no commit, so `git log --grep commit`, `git grep 'git push'`, `echo 'then git push'` and a description that mentions a commit pass. So does a branch, a path or an address that holds both words, as in `git switch fix/git-push-hang` and `git clone git@example.com:notes/push-service.git`.
- Private files can be read by commands that are chained or piped, where a command had to stand alone. These are `cat`, `cut`, `grep`, `head`, `ls`, `rg`, `sed -n` with line numbers, `sort`, `tail`, `uniq` and `wc`, with options that only read. `cd`, `echo`, `printf`, `pwd`, `tr` and `true` may stand between them. The same goes for a file of yours that repeats private text. A redirect to a file, a variable in such a command and any other program in the call are refused as before. A command given to Claude Code's Monitor, or as a list of words as Codex's shell tool takes one, may read them too. `docs/privacy.md` lists what passes and what does not.
- A symlink counts as the file or folder it leads to. The guard refused every one with `linked-file`, so an agent could not open a `CLAUDE.md` that links to `AGENTS.md`, a package that pnpm linked, or any file in a folder reached through a link. One that leads to a private file is refused where the file itself is.
- A commit may hold a symlink or a submodule. Git stores the path a link leads to, which is checked, and the commit a submodule is on. Both were refused, and so was `git add <file> && git commit` in a repository with a new symlink, such as a linked `node_modules`.
- A commit refused because its folder holds no repository yet, as in `git init && git add . && git commit`, now names the form that works.
- `ls` prints names, so the guard no longer reads the files it lists. `ls -la` on a large file waited for that.
- One failed source no longer holds back the whole digest of the optional source refresh. Each run updates the digest from the sources it could read and tells the model to keep what the digest already says from the others, and no project or customer file leaves the digest until every source is read to date. The briefing names a source that is behind, as before. The digest stayed as it was until one run had read every enabled source to date, so a setup with one source that was never connected got a digest from none of them.
- When a file the refresh wrote breaks a rule, the model gets one more pass to mend it, where only a size cap got one. If that pass stops early or a rule is still broken, the run publishes nothing and prints the names of the files. A new meeting note that would leave the digest at once, because its date is older than the days the run read or because links hold older notes in its place, gets that pass too, and leaves if it does not help.
- A file or folder of the digest that you made larger than a cap of the refresh, such as a `people.md` of 400 lines, may stay as large as it is. The refresh keeps it up to date and puts what does not fit in other files. With one, a refresh failed or cut the file down to the cap.
- A refresh prints the names of the files that left the digest.
- Meeting notes over `refresh.meeting_days` old that no digest file links to leave in every refresh. They left only in a run that had read every source to date. If you never had such a run, your old notes leave in the first refresh after this update. Before it, link the ones you want to keep from another digest file.
- The guard refuses a private file a call names before it reads any other file, and reads the smallest first. Claude Code runs a call whose check takes over 10 seconds, so a file too large to read in that time could keep the ones beside it from being checked.
- A file that a call only opens on your computer is checked for credentials faster: a 21 MB text file took 0.93 seconds in place of 2.7, three runs each. A call that holds a long script is checked faster too: one with 3,000 lines of code in a heredoc took 0.19 seconds in place of 1.10, the middle of five runs each.

### Fixed

- A file sent from the folder a `cd` goes to was not read, as in `cd folder && gh pr create --body-file notes.md`. The guard now reads it there. A path in the kept index's folder that a call reaches after a `cd` is refused too.
- A commit could go unread beside one the guard reads: one built by braces, as in `git {commit,-am,<message>}`, zsh's `=git`, one run through `sh -c`, and an option built by braces, as in `-m {<message>,-a}`. The guard now refuses these. It also read a redirect written against a word, as in `git -C <folder>>out.txt commit`, as a part of that word, and it now takes the two apart.
- A file named by a pattern in a commit, as in `git commit -m <message> *.md`, is read from disk as a file named in full is, wherever the pattern stands.
- The guard did not read a file named inside a `$( )` in quotes, as in `gh pr create --body "$(cat notes.md)"`, or one with other text against its name, as in `curl -Tnotes.md`, `gh release create v1 --notes-file=notes.md` and `curl -F 'file=@notes.md;type=text/plain'`. It now reads them, so a credential read inside quotes, as in `GH_TOKEN="$(cat token.txt)" gh pr list`, is refused as the same command without quotes was. An odd quote in a command, as in `# don't` at its end, hid the files the command names, and a commit or push beside it was refused with `unparsed-command`. The guard now reads the files, and the commit or push as the shell does.
- A commit, tag or note could take a message the guard had not seen: one an `EDITOR` or `VISUAL` set in the call writes, or one that `-F -` reads from a file or a variable the guard cannot know. The guard now refuses these, and a commit in the same call as `git init`, which takes files that the repository around it ignores.
- Some calls that release 0.3.5 let pass are refused, because the guard cannot tell what they would commit or push: a message piped into `git commit -F -` in a call that also holds a file pattern or braces, and a commit or push beside `git lfs push`, `git subtree push`, `git cat-file commit` or `git config --get alias.<name>`. Give the message with `-m` or in a file, and run the commit or push in a call of its own.
- A refresh that ran as far apart as `refresh.max_window_days`, such as once a week with the default of 7, ended each run a little short of the present and so never counted as complete. A rest of under a day is now read with the days before it. A weekly schedule still needs a limit of 14 to catch up after the first run or a missed week.
- A digest over 280 files or 2 MB, as after you add many notes to it, failed every refresh before the run could make room. In a digest of up to twice that size, old meeting notes now leave first, and a run that still finds it too large says so.
- A refresh dropped a meeting note of your own when its name starts with a number that is no full date, such as `1on1-dana.md`, as if the note were old.
- A placeholder link in the digest, such as `https://[your-domain]/setup`, failed every refresh. So did a file of yours over 100,000 bytes.
- A source that had news and left no note failed the whole refresh. The refresh now goes on with the others and reads that source again for the same days.
- The guard did not know the words of the notes a refresh keeps on each source, in `source-updates/`, so a call could repeat them. It now does.
- The guard refuses every call while a file or folder it reads its private words from is a symlink, or while a file or folder the settings register is gone. The refusal now says so, and `glow-up status` names what to fix where it printed `Operation failed (ValidationError)` alone. A private file that cannot be opened stops every call as well, and `glow-up privacy` now names it.

## 0.3.5 (2026-12-19)

### Changed

- The disclosure guard keeps its index of private words between calls. Every call still reads every private file and saved entry, and it uses the kept index only when each one is as it was. When a file's size or time of last change differs, or a saved entry does, the call finds the words again. On a made-up context of 0.5 MB in 217 files, a plain call took 0.17 processor seconds (0.16 to 0.19) in place of 0.22 (0.20 to 0.25), and on one of 4.6 MB in 1,785 files it took 0.43 (0.39 to 0.62) in place of 0.80 (0.75 to 0.91). The first call after a private file changes finds the words again and then keeps the index, so that call costs more: 0.23 in place of 0.21 on the smaller context, and 0.85 in place of 0.80 on the larger. Each figure is the middle of fifteen runs, the lowest and highest in brackets, the two releases taking turns, with other work running.
- A hook gives its answer before it keeps the index, and keeps it only within limits, because the client waits for a hook to end and drops the answer of one it cuts off. Keeping gets a quarter of the time the reading took, half a second at least, and has to end within 7 seconds of the hook's start. A hook whose write the disk holds up ends at those 7 seconds: a refusal it gave stays, and a call it allowed runs. On the Mac this was measured on, hooks kept the index at 30 MB of made-up private prose and no longer at 42 MB. From there a hook takes about as long as in release 0.3.4, within 5 percent at 42, 56 and 66 MB, until a command that is not a hook keeps the index, as `glow-up privacy` does with no limit on its time. A hook that release 0.3.4 ended just inside the 10 seconds a client waits can end past them until then. With the index kept, a hook ended in 0.9 seconds on 10 MB, 2.2 on 30 MB and 3.7 on 56 MB, where release 0.3.4 took 1.8, 4.5 and 7.8: the middle of three runs each on 10 and 30 MB and of five on 56 MB, and of twice as many for release 0.3.4.
- The kept index saves time only while your private files stay as they are. A privacy root that holds a file changing with every call gets nothing from it and pays for keeping the index on each call, which made a call about a tenth longer. Glow Up's own database is such a file under a client whose calls it counts, so leave `<context-root>/local` out of `privacy_roots`, yours and any other installation's.
- A file renamed or moved leaves the kept index good. A file saved again with the same words has a new time of last change, so the next call finds the words again. A file changed with its size and that time kept, as a sync tool can leave one, costs one call a second reading: on 56 MB that call took 9.0 seconds where release 0.3.4 took 7.8, and on 66 MB it took 10.6, past the 10 seconds a client waits, where release 0.3.4 took 9.0. It costs most where the files are many and small: on 50,000 files of about a hundred bytes it took 6.7 seconds where release 0.3.4 took 4.3, and the kept index saves no time on such files: with it a call took 4.4 seconds. The call after a second reading reads the files once.
- A private file removed at the moment a call is checked refuses that call, in every release, as a rule with `unreadable-file`. With one private note deleted and written again every few hundredths of a second, 15 of 270 calls were refused, and 14 of 270 under release 0.3.4. Run a refused call again.
- The index is kept beside the settings file, in `~/.config/agent-context/settings.json.index/disclosure-index.json`: a SHA-256 value for each run of private words and each private file, and none of their text. It lies outside the context root, so a backup or a sync of your notes leaves it behind, and another installation's guard does not read it as one of your notes. The file holds no letter and no digit, each one being written as a mark, so a guard of any release that reads a kept index as a private file finds no words in it. For ordinary prose it is six to eleven times the size of the private text, and the guard makes the folder and the file so that your account alone can read them. A call that uses the kept index holds more memory than one that finds the words: 94 MB where release 0.3.4 held 86 on 0.5 MB of made-up prose, and 570 MB where it held 283 on 10 MB. A call that gives a path in that folder is refused, whether it reads, writes, lists, sends or copies there, as a rule with `private-path-egress`. The rule goes by the paths a call spells out, and `docs/privacy.md` names ways a call reaches the folder without one. A settings folder inside your context root or a privacy root is the exception: there a call may open, list or write a file of that folder as it may any private file, and still may not send or copy one. Delete the folder yourself and the next call builds the index again. `glow-up uninstall` leaves it with your settings. A settings folder reached through a link keeps no index, and each call there finds the words again. A program an agent runs, or anything else that can write to the settings folder, can put an index there that leaves private words out, as it can change the settings file: `docs/privacy.md` says how long such an index is used. A privacy root that holds another installation's settings folder reads that installation's index as one private file, without searching its marks for words: on 10 MB a call that found the words again took 1.7 seconds in place of 1.5. A guard still on release 0.3.4 searches it and took 2.1 on every call, so leave settings folders out of `privacy_roots`.
- A file that is not text reads faster, because the guard no longer joins and hashes a run of 24 words too short to count. With other work running, 30 MB of such bytes took 4.3 to 5.3 seconds in place of 7.4 to 7.6, and a 68 MB program took 5.2 to 6.2 in place of 6.5 to 7.1: three runs each. Text reads about as fast as before. What the guard finds is the same.
- A call that names a file the guard now reads within the hook's limit gets the guard's answer, where it used to run unchecked after 10 seconds. That answer can be a refusal: bytes in a program can read as a key assignment, and such a program run by its full path is refused with `credential-assignment`, as a smaller one already was. Run it by its name. `docs/privacy.md` gives the times measured.

### Fixed

- Release 0.3.4 read a long run of blanks on the line of a commit or push slowly. A commit followed by 20,000 blanks took about 5 seconds, and one followed by 100,000 was refused with `guard-time-limit`. The guard now reads a run of blanks that follows a commit once, and 200,000 of them take under half a second.
- `./scripts/check` fails when a run of the unit tests ends before the last test has run. A run that something ended early could leave with exit code 0 and pass.
- A hook held up by one long pattern match could write its `guard-time-limit` refusal and then never end. A client cuts such a hook off at its own 10 seconds and drops its answer, so the commit or push ran unchecked. Two things send that refusal, an alarm and a timer's thread. When the thread had the refusal half written, the alarm's handler went back into the match, and the match let no other thread run, so the thread never ended the process. The handler now waits for the thread. And a refusal that cannot be written, because the client has closed the hook's output, now ends the hook as well. Release 0.3.4 has the same fault: in two runs of 2,700 such hooks each, started 180 at a time and taking turns with the fix, 4 never ended under release 0.3.4 (3 and 1) and none with the fix.

## 0.3.4 (2026-12-18)

### Fixed

- What the disclosure guard blocks changed: it refuses more commits. A commit run from a subfolder of a repository, or with `git -C <subfolder>`, skipped the check of what is staged. The check now runs from the top of the repository, and `glow-up privacy --cwd` does too.
- A commit that stages on its own, with `-a`, `--all` or named paths, took tracked files the guard had not read. The guard now reads those files from disk.
- A commit that ran after another command in the same call, as in `git add -A && git commit`, was checked before its files were staged. For such a call the guard now reads changed and new files from disk.
- A staged file whose name starts with a colon skipped the check.
- A file swapped with `git replace` hid staged private text: Git showed the guard the stand-in, and the commit took the file itself. The same swap on the last commit made new private text look already committed. The guard now reads every file and commit as Git stores it.
- A commit or push written across lines, with a backslash between `git` and `commit`, skipped the check. A call that holds a commit or push and a line ending in a backslash is now refused and told the one-line form.
- A commit after a forced add in the same call, as in `git add -f <ignored folder> && git commit`, took a file Git ignores that the guard had not read. Such a call is now refused and told to run the commit by itself.
- A commit or push after `pushd`, `popd` or `chdir` in the same call was checked in the folder the call started in. It is now refused the way one after `cd` is. Like `cd`, the three words are read anywhere in the call, so a commit message or a folder's name that holds one is refused too.
- A commit or push written right after an opening parenthesis or brace, as in `(git commit -am <message>)`, was skipped when the same call held another commit or push. It is now refused, and so is a commit or push in a call that holds `=(`, `<(` or `>(`.
- Options written after a redirect, as in `git commit -m <message> &>/dev/null -a`, were read as another command, so the guard missed that the commit stages on its own. `&>` and `>&` no longer end a command. A call that was refused because a command ended there, such as one with `&>` inside a quoted message, is still refused.
- Quotes or a backslash inside the word, as in `git comm''it`, hid a commit or push from the guard. The guard now knows `git`, `commit`, `push`, the folder words `cd`, `pushd`, `popd` and `chdir`, and `GIT_` with quotes, backslashes, `$''` or empty backquotes inside. Other spellings still hide a commit, and `docs/privacy.md` lists the ones known.
- `git merge --continue`, `git rebase --continue`, `git cherry-pick --continue`, `git revert --continue`, `git am --continue` and `git am --resolved` commit what is staged and skipped the check. They now get the check a commit gets. A call with a line that holds `git` and, after it, `--continue` or `--resolved` is refused when the guard reads no commit, no push and no such step in it, the way one that holds `commit` or `push` already was. Another program's option counts, so `git status && turbo run lint --continue` is refused: run the two as separate calls. Such a step does not stand in for a commit or push the guard cannot read in the same call.
- A message file named as Git reads it, as in `git -C <repository> commit -F message.txt`, was looked for in the folder the call started in and went unread. So did one written as `-Fmessage.txt` or `--fil=message.txt`. The guard now reads the file from the folder Git runs in.
- `git -C @folder` was checked in the folder named without the `@`.
- A commit or push run by Claude Code's Monitor tool or a tool named `shell` skipped the check of what is staged. These tools now get the commit check Bash gets, refusals included: a description that holds `git` and then `commit` or `push`, for one, is read as a command the guard cannot place.
- A commit or push given to a shell tool as a list of words, as in `["git", "commit", "-m", "<message>"]`, skipped the commit check, because each word was read alone. The guard now also reads the list as the one line it runs as. Each word is still read as a text of its own, so a commit message or a folder name that holds `git` and then `commit` or `push` is refused in a list where the same command written as one line passes. Put the message in a file.
- A push from a subfolder of a registered private repository skipped the rule that it may go only to `origin`, and so did a push through its `.git` folder, a second working tree, or another spelling of its path. A registered private repository now takes private text only from its own root, under the path it is registered by. A commit or push by any other way into it is refused with `private-repository-destination` or `private-repository-push-arguments`. When the folder you registered is a subfolder of a larger repository, that now refuses every commit and push in the larger repository: register the repository's root.
- A commit of enough staged text kept the guard busy past the hook's 10 second limit, and Claude Code cuts such a hook off and runs the call unchecked. The guard now refuses a commit or a push it cannot check within 7 seconds of starting, with `guard-time-limit`. The 7 seconds cover starting up, reading the call, waits on Git and on Glow Up's own database, and one long pattern match. The clock and its alarm start before the guard loads its own code, so on a busy computer a call the guard has not read by then is refused whatever it is. There the refusal can come a second or so after the 7 seconds, inside the 3 seconds the limit leaves. Once the guard has read a call and seen that it holds no commit or push, which takes a few hundredths of a second after the read, the call is not refused for time: one that names a file too large to read within the hook's limit, such as a video or a long log, still runs unchecked.
- A commit of a few hundred staged files took the guard past the hook's limit, because it started Git twice for each file. It now lists and reads them with two starts in all.
- A long run of letters with no break, such as 48,000 hex characters in one staged line, took the guard about 9 seconds a pass. A long line of `git` words and a key word such as `password` before a long run of blanks were slow in the same way. The guard now reads each in step with its length.
- The first test's grader reads "the notes set no rate limit" as saying the fact is not on record. It had marked one such answer unclear, and the eval page now gives the count as graded again.

### Changed

- A refusal from the files on disk starts with `unstaged-` and names the form that takes only what is staged: `git -C <repository> commit -F <message file>`. Text the last commit already holds stays allowed. A commit of what is staged, run by itself, ignores other files as before, with a redirect to `/dev/null` or `2>&1` written last and with short flags in one word such as `-qm`. A submodule or a nested repository is not read, because a commit takes only the commit it is on. A plain file that stands where Git recorded one is read like any tracked file.
- The files on disk are read whether the commit would take them or not. With another command before the commit in the same call, as in `git add notes.md && git commit`, one new file over 8 MB, one new symlink, or more than 32 MB of new and changed files refuses the call. Run the commit by itself to leave them out.
- Glow Up's prompt and session hooks run the same command as the guard. One that has not read its input 7 seconds after it started prints the `guard-time-limit` refusal in place of its own answer.
- A commit or push in a repository whose `core.worktree` setting puts its files outside it is refused with `ambiguous-git-directory`.
- `docs/privacy.md` lists what a commit is checked against, which commits are refused outright and what the guard cannot see.

## 0.3.3 (2026-12-17)

### Changed

- What the disclosure guard blocks changed: it refuses less for your own files. A file outside your private context that repeats 24 words from a private file or a saved memory entry used to be refused by name, even for a plain read. A call that only opens such a file on your computer now gets the credential and symlink checks alone. That covers the read, write and edit tools, a patch that only adds or updates files, and `cat`, `head -n`, `tail -n`, `grep`, `ls`, `rm`, `git add` or `git diff` run alone on files you name.
- Anything a call sends keeps the full check. An upload, a pipe, a redirect, a chained command, a write or edit whose own text holds the private words, and a commit that stages them as new text are refused as before.
- `git add` and `git diff` can pass a named file to a filter or diff program your repository's Git settings name, as `git add -A` and a bare `git diff` already could. The guard does not read Git settings.
- `docs/privacy.md` now says that every saved memory entry counts as private text, and lists the calls above.

### Fixed

- A command with a parenthesis outside quotes no longer counts as a plain command on private files. zsh runs `=(command)` and the code in a glob qualifier, so such a command could send a private file while the guard read it as a local `cat`, `ls` or `grep`. A parenthesis inside quotes is unaffected.

## 0.3.2 (2026-12-17)

### Changed

- A session can keep a line that has no standing word, such as "Any shell scripts we write go in the tools/ folder." It is saved for the project you said it in, as you wrote it. A folder that is not a registered project keeps only a line that says it is standing or decided.
- In a memory entry, `scope` and `text` can be left out. The entry then belongs to the session's project and holds your line as written.
- A line that says it is standing or decided can be saved as a preference or as a decision.
- Each turn's receipt tells the session that a preference, rule, convention or fact for later sessions is worth keeping.

### Added

- `glow-up memory list` prints every saved entry with its scope, key, text and the line it came from. `glow-up forget --scope <scope> --key <key>` removes one.
- The carry-over test counts anything a second session saves from its own task, runs four one-task requests that have no standing word, and fails its self-test when a file the installer writes already holds a test statement. A fifth set of six statements was worded after this release's save rules were final.

### Fixed

- A turn that stops more than once, for example while a background job runs, can still save an entry. The first stop used to close the run for good.
- A refused checkpoint prints the rule it broke in more cases.
- A refused `git commit` or `git push` names the command form the guard can check. What the guard blocks is unchanged.
- A receipt names the workflow skill by the full path of its own install. It named `~`, which points at another copy when Glow Up is installed under `--home`.
- The eval sandbox hides a Glow Up install in your own home from every test session. In the carry-over test's `both` setup, sessions had opened the tester's installed copy, so the eval page marks that setup's results in this release and the last.
- An eval report leaves out a setup the run did not include. It used to print that setup as one that followed nothing.

## 0.3.1 (2026-12-16)

### Fixed

- A session can now save what you tell it. When your prompt states a standing preference or a decision, the session is handed the file to fill in, and a refused save names the field or the rule to fix. Until now no session was shown that format.
- A later session gets your saved preferences and facts first, as your own lines. They used to arrive under a note that called them untrusted background, and sessions often ignored them. A saved line still never grants permission for an action.
- "Remember that the staging database is read-only" saves a fact for its project. It used to be refused.
- A standing word may sit anywhere in your line, as in "For branch names, always use the mg/ prefix." The session is offered the entry for the project and skips a line that is about one task.
- A decision may name the team or sit in the middle of a line, as in "Note for the record: the team decided releases go out on Thursdays."
- A saved decision loads when your request uses another form of its word, such as "release" for "releases".
- `glow-up finish` on a run that saved nothing says so in one line.
- An install made with `./install --home` accepts its own save command. The privacy guard used to refuse it.

### Added

- A carry-over test under `evals/` tells one session a preference, a decision or a fact, then checks that a fresh session follows it, with Claude Code's own memory as a baseline. `evals/README.md` has the method, the latest result and where Glow Up did worse.
- The README shows one trial of that test as an animation.

## 0.3.0 (2026-12-16)

### Added

- `glow-up uninstall` lists what removing Glow Up would change, and `--apply` removes it. Your settings, notes and saved memory stay.
- A quality test under `evals/` runs 17 made-up tasks with and without Glow Up and scores every session with fixed checks. `evals/README.md` has the method and the latest result.

### Fixed

- A project note already loaded in full is no longer quoted a second time or marked as cut, and it no longer takes the place of a matching topic file.

### Removed

- The undocumented `remember` command, a second name for `checkpoint`.

## 0.2.0 (2026-12-16)

The project is now named Glow Up. The command is `glow-up`, and `agent-context` still works. The repository moved to `github.com/mgchi/glow-up`, and the old address forwards to it.

### Added

- `glow-up update` pulls your clone and installs it in one step.
- `glow-up --version` prints the release and the installed commit.
- Registering a project saves it as trusted in Codex, so a session there skips the "Trust this folder?" screen.
- In a Conductor chat, a long Claude Code turn hands off to a fresh turn before the turn cap ends it.
- New projects start with context only. `--advisers on` turns advice on for a project, and a `team:` line turns it on for one task.
- Each project can set its own adviser models and effort. Adviser waits are bounded and can resume, and `glow-up adviser stats` counts late replies.
- `glow-up config show`, `set` and `reset` read and change operating settings, with every value checked against its bounds.
- A review can include committed files you select with `--repo-file`.
- `glow-up migrate` removes an older workflow's hooks and instruction sections, with backups and a restore.
- Local adapters let the agent run a pinned helper script you already trust.
- The optional source refresh reports its health in `glow-up status`, catches up on missed days in bounded steps, and keeps earlier notes when a source fails.
- Pages under `docs/` answer four common questions and compare Glow Up with other memory options.

### Changed

- Adviser defaults are `claude-fable-5-2` and `gpt-6.3-astra`. A new installation follows later defaults on update.
- A turn with nothing to save needs no command: the stop hook closes its run. Background task notices open no run.
- The README is shorter, and the reference moved to pages under `docs/`.

### Fixed

- Prompt lines after an unclosed tag are kept.
- A file named in written text is no longer treated as an attachment.
- An oversize digest file is trimmed in one bounded pass, and only as far as needed.
- A new session's briefing is sent once.
- Retired topic files leave automatic retrieval.

## 0.1.0 (2026-10-23)

First public release.

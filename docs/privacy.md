# Privacy

Glow Up stores context on your computer and guards against accidental leaks.
It cannot make a hosted model private, and the guard is best effort. Review
what leaves your computer.

## What leaves your computer

- **To your lead model:** every packet a session loads.
- **To advisers:** a sanitized task, the draft answer and the evidence the
  lead chose. Repository files go only when you allow it. See
  [Advisers](advisers.md).
- **To connected services:** nothing, unless you turn on the
  [optional source refresh](refresh.md).

Your providers' retention and account policies apply to all of it.

## The disclosure guard

A hook checks every tool call before it runs. It refuses a call that would
carry text or files from your private context somewhere else. Private means
the context root and a project's `context_sources`, `privacy_roots` and topic
files: `topic_sources` and the top-level Markdown files in `topic_dirs`.
Every saved memory entry counts as private text too: its text and the line it
came from.

The guard knows private text by its words. A run of 24 words from a private
file or a saved entry is private wherever it appears, and so is an exact copy
of a private file. Anything a call sends is checked in full: the text of the
call, a file it names to attach or upload, and what a commit would take.

It knows the words of the files a project registers, of every file under
`privacy_roots`, and of the Markdown files that lie directly in the context
root, in a folder of `workspaces` or in a project's `context_dir`, or in one
of their `projects`, `customers`, `meetings`, `source-updates` and `local`
folders. Any other file in the context root, such as `notes.txt` or
`archive/plan.md`, is private by its path alone: a call may not send the file,
and may repeat its words. Name its folder in `privacy_roots` to have its words
known too.

These stay allowed, because they keep private data on your computer:

- The file read, write and edit tools on a private file, when the call
  carries only the path and the content or edit. The text is still checked
  for credentials.
- Commands that only read and print: `cat`, `cut`, `grep`, `egrep`, `fgrep`,
  `head`, `ls`, `rg`, `sort`, `tail`, `uniq`, `wc`, and `sed -n` with line
  numbers such as `1,20p`. One call can chain or pipe them, use `cd`, `echo`,
  `printf`, `pwd`, `tr` and `true` between them, and name files with a
  pattern such as `*.md`.
- `glow-up` commands that take private files, `mkdir` of a private folder,
  and `rm -- <files>` for a run's own input files, alone or in a call with
  the commands above.
- A patch that touches only private files, and a deletion-only patch for a
  run's own input files.

A call that names a private file is refused when it also holds one of these:

- Any other program, such as `find`, `awk`, `cp`, `curl` or a script, even one
  that is not given the file.
- An option the guard does not know to only read, such as `sort -o`,
  `grep -R` or `tail -f`, or an option written after a file's name.
- A redirect to a file other than `/dev/null`, a command substitution, a
  parenthesis outside quotes, or a variable in a command that reads.
- A private file and a file of another kind in one command. Two commands may
  read them in one call: `cat <private file>; cat <other file>`.
- A patch that mixes private and public files.
- A deletion of canonical context.

A symlink counts as the file or folder it leads to. One that leads to a
private file is private wherever it lies, and any other is read as the file
itself would be.

No file whose words the guard knows may be a symlink, nor may a folder on the
way to it, and every file and folder the settings register has to be there.
Until that is so the guard refuses every call, with a reason that starts with
`linked-` or with `hook-validation`. In a terminal, `find <folder> -type l`
lists the symlinks of your context folder or of a privacy root, and
`glow-up status` names the setting or the file to fix. A private file that
cannot be opened stops every call too, and `glow-up privacy` names it. A
folder that cannot be opened stops none, and the guard sees no file in it.

The guard knows a private folder by the path you registered. On macOS the
same folder answers to other spellings, in another letter case or under
`/System/Volumes/Data`. A file named that way is known only by its words.
The guard reads a name that starts with `~` as your home folder, as a shell
does outside quotes. In quotes the same name is a folder called `~`, and the
guard does not read a file under it.

The guard finds a file by the name the call spells out. It knows the folder a
`cd` goes to, and takes one that is not there for a folder the call makes.
Where a `cd` may fail or not run, it looks in the last 8 folders the call may
be in by then, and it reads a loop as if it ran once. It reads a file named
inside a `$( )`, as `notes.md` is in `gh pr create --body "$(cat notes.md)"`,
one written against an option that attaches it, as in `--body-file=notes.md`,
and one in a form, as in `curl -F 'file=@notes.md;type=text/plain'`. These
names it does not find, so a call can send such a file unread:

- **A name the shell puts together**: one from a variable, `$HOME` included,
  one from the output of a command, and one from a pattern, as in
  `curl -T "$FILE"` and `curl -T notes*`. A pattern is found when it starts
  with the path of a private folder, written from the folder the call starts
  in. A text that comes from a variable or a program goes unread the same way,
  and so does a file in a folder that a `cd` reaches by such a name, as in
  `cd "$HOME" && curl -T notes.md <address>`.
- **A name with other text against it**, as in `--env-file=notes.md`,
  `curl -sTnotes.md`, `gh release upload v1 'notes.md#Notes'`,
  `docker run -v ~/notes:/data` and a `file://` address.
- **A name in a folder that an option gives**, as in `tar -C ~ -c notes`.
- **What a folder holds**, as in `rsync -a docs/ <host>:` with a file in `docs`
  that repeats private words, and `scp -r ~ <host>:` with the private folder
  further in. A private folder is found by its own path.
- **A name in a text handed to another shell or program**, as in
  `sh -c 'curl -T notes.md <address>'`, unless it starts with `/`, `~/`, `./`
  or `../`. The guard does not follow a `cd` in that text.
- **A name in a `$( )` in quotes, or in the folder a `cd` goes to**, where the
  call holds a form the guard does not read, such as `$(( ))`, `case` or
  backquotes.

A commit or a push has 7 seconds to pass the guard, counted from the start of
the guard's process. Claude Code cuts off a hook that outlasts the hook's own
limit, 10 seconds as installed, and runs the call unchecked. So a commit or a
push the guard cannot check in time is refused with `guard-time-limit`. The 7
seconds cover the whole check: starting up, reading the call, and every wait
on Git or on Glow Up's own database. A commit runs out of time when it gives
the guard a lot to read: tens of megabytes of staged text, or a large file
named in the same call. Commit fewer files at a time, and name fewer or
smaller files in the call.

Any other call is not refused for time. The guard reads every file a call
names, a program run by its full path included, and keeps reading until it
answers or Claude Code cuts it off. So a call that names a file too large to
read within the hook's limit runs with that file unchecked: a video, a large
program, a long log. The guard refuses a private file by its name before it
reads any other, and it reads the smallest first, so a large file does not
keep the ones beside it from their check. On the Mac this was measured on,
with other work running, 20 MB of text took 2 to 5 seconds to read, 30 MB of
bytes that are not text took 4.3 to 5.3, and 150 MB took 23. A call's own text
is read the same way, before any file. The slowest texts known, each repeated
up to the hook's input size, took 4 to 6 seconds there: a key word and `=` in
unbroken runs, and one-letter programs joined by `|`. With three kinds of
encoded characters in it, such as `%41` and `&amp;`, the first took 29,
because the guard reads each way to decode them, and that call runs unchecked.

Bytes in a program can read as a key assignment. On that Mac two of the five
Homebrew programs over 20 MB are refused with `credential-assignment` when a
call runs them by their full path. Run such a program by its name.

The guard checks your private context on every call. It reads every private
file and saved entry each time. For prose, finding their words takes most of
that time, so the guard keeps what it found and uses it again once it has read
every file and found each one as it was. When a file's size or time of last
change differs, or a saved entry does, the call finds the words again.

What it found is kept beside the settings file, in
`~/.config/agent-context/settings.json.index/disclosure-index.json`: a SHA-256
value for each run of private words and each private file, and none of their
text. For ordinary prose the file is six to eleven times the size of the
private text. A call that uses it holds more memory than one that finds the
words: 94 MB where release 0.3.4 held 86 on 0.5 MB of made-up prose, 570 MB
where it held 283 on 10 MB, and 2.8 GB where it held 1.4 on 56 MB, the middle
of five runs each on the smaller two and of three on 56 MB, and of twice as
many for release 0.3.4. The guard makes the folder and the file so that your
account alone can read them. A copy that is damaged, or was made from other
files, by other guard code or under another Python, is built again. When the
guard cannot keep a copy, it finds the words on every call, as it does where
the settings folder is reached through a link.

The index lies outside your context root, so a backup or a sync of your notes
leaves it behind, and another installation whose privacy root holds your
context root reads no index there. A call that gives a path in the index's
folder is refused, whether it reads, writes, lists, sends or copies there, as
a rule with `private-path-egress`. A settings folder inside your context root
or a privacy root is the exception: there a call may open, list or write a
file of the index's folder as it may any private file, and still may not send
or copy one.

A hook gives its answer before it keeps the index. The client waits for a hook
to end and drops the answer of one it cuts off, so keeping the index has
limits: it gets a quarter of the time the reading took, half a second at
least, and it has to end within 7 seconds of the hook's start. An index that
cannot be kept in that time is not written, and the next call finds the words
again. A hook whose write the disk holds up ends at those 7 seconds: a refusal
it gave stays, a call it allowed runs, and a later call that builds the index
removes the copy it left. On the Mac this was measured on, with other work
running, hooks kept the index at 30 MB of made-up private prose and no longer
at 42 MB. From there a hook takes about as long as it did in release 0.3.4,
within 5 percent at 42, 56 and 66 MB, until a command that is not a hook keeps
the index, as `glow-up privacy` does with no limit on its time. A hook that
release 0.3.4 ended just inside the 10 seconds a client waits can end past
them until then, and that call runs unchecked. With the index kept, a hook
ended in 0.9 seconds on 10 MB of that prose, 2.2 on 30 MB and 3.7 on 56 MB,
where release 0.3.4 took 1.8, 4.5 and 7.8: the middle of three runs each on 10
and 30 MB and of five on 56 MB, and of twice as many for release 0.3.4.

The kept index saves time only while your private files stay as they are. A
privacy root that holds a file changing with every call gets nothing from it:
each call finds the words again and then keeps the index, which made a call
about a tenth longer there. Glow Up's own database is such a file under a
client whose calls it counts, so leave `<context-root>/local` out of
`privacy_roots`, yours and any other installation's.

A file renamed or moved leaves the kept index good. A file saved again with
the same words has a new time of last change, so the next call finds the words
again. A file changed with its size and that time kept, as a sync tool can
leave one, costs one call a second reading: the guard reads every file to
learn that the index is stale, removes it, and reads them again for their
words. On 56 MB that call took 9.0 seconds where release 0.3.4 took 7.8. On 66
MB it took 10.6 where release 0.3.4 took 9.0. That is past the 10 seconds
after which Claude Code cuts a hook off and runs the call unchecked. The
second reading costs most where the files are many and small: on 50,000 files
of about a hundred bytes that call took 6.7 seconds where release 0.3.4 took
4.3, the middle of seven runs and of fourteen for release 0.3.4. The kept
index saves no time on such files: with it a call took 4.4 seconds. The call
after a second reading reads the files once.

A call is refused when a private file is removed while the guard checks it, as
a rule with `unreadable-file`. Run the call again.

The refusal of a path in the index's folder goes by the paths a call spells
out, and the guard sees only the calls a client shows it. A call that reaches
the folder another way is not refused by it. Such ways include a shell
pattern, a variable, braces or a command substitution, in a path or in a `cd`
before it, a path a program puts together, a command that walks the settings
folder as `tar` or `grep -r` does, a `file://` address, and another name of
the same volume. A program an agent runs, or anything else that can write to
the settings folder, can put another index in the kept one's place, as it can
change the settings file that says what the guard checks. A copy made to match
your current files is used as it is, so private words it leaves out pass the
guard until a private file or a saved entry next changes. Delete the folder
yourself to have the index built again. The index holds none of your words, so
the guard knows it by its folder alone: a copy made elsewhere, or the folder
spelled in another letter case on a volume that ignores case, is a file like
any other to the guard.

The folder is the guard's own. It writes over a file named
`disclosure-index.json` there. On a volume that ignores letter case it writes
over that name in any letter case, and the file keeps the spelling it had. It
takes a file named `.disclosure-index.json.` and eight more lower-case
letters, digits or underscores for a copy it was writing, and the next call
that builds the index removes such a file once it is a minute old. Where a
privacy root holds the settings folder, the guard reads neither the index nor
such a copy as a private file.

The kept index holds no letter and no digit: each one is written as a mark. So
a guard of any release that reads a kept index as a private file finds no
words in it, whatever the file is named: a backup of yours, or the index of
another installation whose settings folder lies under your privacy root. It
still counts as one private file, which every call reads, and a change to it
has the guard find the words again. This release reads a file of marks without
searching it for words. Release 0.3.4 searches it. With such an index under
the privacy root, a call that found the words again took 1.7 seconds on 10 MB
of made-up prose, 7.1 on 46 MB and 8.5 on 56 MB, where release 0.3.4 took 1.5,
6.6 and 7.8 with no index there. On 10 MB the calls after it took 0.8. A guard
still on release 0.3.4 took 2.1, 9.1 and over 11 seconds on every call, the
last of them past the 10 seconds a client waits: the middle of seven runs each
on 10 MB and of three on 46 and 56 MB. These runs had less other work beside
them than the ones further up, where release 0.3.4 took 1.8 seconds on 10 MB.
Two installations whose privacy roots each hold the other's settings folder
never settle: the index one keeps is a changed file to the other, whose next
call finds the words again and keeps its own. Leave settings folders out of
`privacy_roots`.

A copy rewritten in letters and digits, as base64 or a hex dump, is a file of
words to the guard. Made again each time the index changes, such a copy grows
the index every round: on made-up notes a base64 copy more than tripled it
each time. Keep such copies out of `privacy_roots`.

If every commit is refused for time, that context is too large to read in
time: narrow `privacy_roots`. On a busy computer a slow start counts against
the 7 seconds too, and the refusal itself can come a second or so late. The
limit leaves 3 seconds for that. A guard that has not started at all by the
hook's own limit cannot refuse, and Claude Code runs that call unchecked.
Until the guard has read its input, nothing says whether the call is a
commit. So a hook that has not read its input 7 seconds after it started
prints this refusal whatever the call is. Telling what the call is takes a
few hundredths of a second more, so a call read in the last moment before the
7 seconds can get the refusal too. Glow Up's prompt and session hooks run the
same command, and one of them in that state prints it in place of its own
answer.

### Your own files that repeat private text

A file outside your private context can hold a run of private words. A note
you keep in a repository and also saved as a memory entry is one example. A
call that only opens such a file on your computer is checked for credentials,
and the words already in the file are left alone:

- The file read, write and edit tools, when the call carries only the path,
  a line range, and the content or edit.
- A patch that only adds or updates files.
- The commands above that only read, alone, chained or piped with each other.
  `ls` prints names, so the guard reads no file it lists.
- `rm`, `git add` and `git diff`, each run alone on files you name. The Git
  commands may take `git -C <directory>`, and `git diff` may take `--cached`
  or `--staged`.

The text a call writes is still checked, so a write, an edit or a patch is
refused when its own text holds the private words. Every other call that
names the file gets the full check and is refused: a redirect to a file, an
upload, a script or a formatter run on the file, a command chained to the
`rm` or the `git add`, and a commit that stages the private words as new text.

Git can pass a file to a program your repository's Git settings name, such
as a clean filter or a diff driver. The guard does not read those settings,
for these two commands or for `git add -A` and a bare `git diff`, which name
no file and were always allowed.

### What a commit is checked against

A commit is checked from any folder of the repository, against everything
its call could put in it:

- What is staged, always. `--continue` after a stopped merge, rebase,
  cherry-pick, revert or `git am` commits what is staged, and gets this check.
  So does `git am --resolved`.
- The message file named with `-F` or `--file`, read from the folder Git runs
  in, which `-C` or a `cd` before it can set.
- Tracked files as they are on disk, when the commit stages on its own with
  `-a`, `--all` or named paths, or holds a file pattern or an option the guard
  does not know.
- New files as well, when another command runs before the commit in the same
  call, as in `git add -A && git commit`.

Text the last commit already holds is not new, so it stays allowed. Both are
read as Git stores them, so a file swapped with `git replace` is read as
itself. A symlink adds the path it leads to, which is read as its text. A
submodule or a nested repository adds only the commit it is on, so its files
are not read. A plain file that stands where Git recorded a submodule is read
like any tracked file. A redirect such as `2>&1` or
`&>/dev/null` does not end the command, so options after it still count as
the commit's. A refusal from the files on disk starts with `unstaged-` and
names the form that takes only what is staged:
`git -C <repository> commit -F <message file>`. Stage the files you mean,
then run the commit by itself.

The files on disk are read whether the commit would take them or not. With
another command before the commit in the same call, one new file over 8 MB or
more than 32 MB of new and changed files refuses the call. Run the commit by
itself to leave them out.

The guard reads a call the way a shell does. It follows commands that are
chained, piped, grouped in parentheses, run in an `if` or a loop, or written
over several lines, and it knows the folder a `cd` goes to. A message can be a
text of several lines, given as `-m "$(cat <<'EOF' ... EOF)"` or as
`-F - <<'EOF'`.

A name or a text that only mentions a commit or push is no commit: a branch
called `fix/git-push-hang`, `git log --grep commit`, `git grep 'git push'` or
`echo 'then git push'`. A program in the same call, such as a script or a test
run, could run such a text. When the call holds one, the guard refuses a text
that mentions a commit or push if it is piped on, put in a file, or given to a
command that writes files, such as `cp` or `tee`.

The guard refuses a commit or push when it cannot tell what the call would
take, and names the same form. These are the reasons:

- **A word only the shell knows.** A variable, backquotes or `$( )` in a
  commit's message, options or file names, apart from the `cat` form above. The
  same goes for the message of a tag or a note, for the words of a `git add`,
  a merge or a rebase in the same call, and for what is piped or redirected
  into `git commit -F -`. A pipe can hold what any command of the call prints,
  so with one the whole call may hold no such word, no file pattern and no
  braces. Put the message in a file. A push may hold such words, as in
  `git push origin "$BRANCH"`.
- **A message in the `cat` form that names a commit or push itself.** The
  bash of macOS can end such a text early and run the rest. Put the message
  in a file.
- **An unknown folder.** A `cd` to a variable or to a folder that is not
  there, a `cd` in a loop, before the commit or after it, a `cd` that can fail
  and let the commit run all the same, `pushd` and `popd`. Write
  `cd <folder> && git commit`, or name the repository with `git -C`.
- **A new repository.** `git init && git add . && git commit` in one call. Run
  `git init` and `git add` in a call before the commit.
- **Another repository, setting or editor.** `GIT_DIR` and variables like it,
  `HOME`, `CDPATH`, `--git-dir`, `--work-tree`, a `core.worktree` setting that
  puts the files outside the repository, and `-c` with a setting other than a
  name, an email, a color, `commit.gpgsign` or an editor that does nothing. An
  editor can write the message, so `EDITOR`, `VISUAL` and `GIT_EDITOR` may
  only be `true` or `:`, as in `GIT_EDITOR=true git rebase --continue`.
- **A program that is given the commit.** `sh -c`, `xargs`, `eval`, `trap`,
  `find -exec`, `env`, `sudo`, `timeout`, a function, an alias or
  `git submodule foreach`, and any program whose own words hold `git` and
  then `commit` or `push`, as in `python3 -c "print('git push')"`. Programs
  that only print or search are the exception.
- **Some Git commands that name a commit or a push**: `git lfs push`,
  `git subtree push` and `git cat-file commit HEAD`, and one that names an
  alias beside a commit or push, as in `git config --get alias.co; git push`.
  Run the first three in a terminal of your own, and the last in a call by
  itself.
- **Git under another name**, such as `git.exe`, `git-commit` or a path other
  than `/usr/bin/git` and `/opt/homebrew/bin/git`. Write `git`.
- **A forced add before the commit**, `git add -f`, in the same call. Git
  ignores the file, so only the check of what is staged can read it.
- **A form the guard does not read**: `case`, `<( )`, `$(( ))`, `$'...'`, a
  `}` after a program's words, a message file named by a pattern, and braces
  that hold an option, as in `-m {<message>,-a}`. So is a heredoc whose tag has
  no quotes, when it holds a `$`, a backquote, two backslashes in a row or a
  line that ends in one. Quote the tag, as in `<<'EOF'`.

The commit check runs for the shell tools the guard knows by name, among them
Claude Code's Bash and Monitor and Codex's shell and exec tools. It reads
every text of the call as a command, except the description Claude Code puts
beside one. A command given as a list of words is read as the one line it runs
as, and each word is read as a text of its own too, because a word can be a
script handed to a shell. So a word that holds `git` and then `commit` or
`push` is refused where the same command written as one line passes: a commit
message that quotes a command, or a folder named `git-tools/push-service`. Put
the message in a file. A command some other tool runs gets the rest of the
guard without the commit check.

The guard reads the files and what is staged before the call runs. It is a
check of ordinary commits, and a call can be written to get past it. These
are the ways known so far:

- What an earlier command in the same call changes: a file it creates or
  checks out from another branch, an ignore file it edits, a stash it applies,
  a link it points to another repository, a nested repository whose `.git` it
  removes, or text it stages from another commit with `git restore --staged`,
  `git reset`, `git read-tree` or `git cherry-pick -n`.
- A file Git ignores, staged in the same call by anything but a plain
  `git add -f`: through `sh -c`, or with `git update-index --add`.
- A commit Git builds from other commits or from patches, as
  `git cherry-pick`, `git merge` and `git am` do, `git am -r` after a stop,
  and a commit made inside a script, through an alias of Git or of your shell,
  or after a Git hook stages more.
- A message that a program prints, as in `python3 notes.py | git commit -F -`.
- An author's name, an email or a setting that a variable or a command gives,
  as in `GIT_AUTHOR_NAME="$X"` or `git config user.name "$X"`.
- Another folder or repository that a sourced file or your shell's own setup
  leads to: `source env.sh && git commit` where `env.sh` holds a `cd` or sets
  `GIT_DIR`, or a `cd` to a bare name where `CDPATH` is set and not exported.
- A file marked assume-unchanged, and a file taken out of the index that is
  still on disk. A commit of named paths takes both.
- A file Git stores in another form than it has on disk, through
  `working-tree-encoding` or a clean filter, until it is staged.
- A command written to hide the commit: `git` in capitals, a pattern in place
  of the program's name, a line break inside quotes or `$( )` before `commit`,
  an empty `${...}` or `$()` inside the word, or the word kept for a later
  command in a variable, in `$_` or in a message Git stores, such as a stash's.
- A message file named right after `--trailer -F`.
- In a command given as a list of words: a message file whose own name reads
  as a commit or push, such as a file called `git push`, and a list a tool
  nests under another key than `command` or `cmd`.

Reading files from disk has a limit of 4 seconds, and a commit that needs
longer is refused the same way.

## Run inputs

Files the agent prepares for a review or a checkpoint belong in
`<context-root>/local/runs/<run-id>/task-inputs/`. The agent removes each one
after the run captures it.

## Checking commits

```sh
glow-up privacy --cwd /path/to/project
```

This checks the staged Git files for private context that the last commit
does not already hold. It needs no hook, and you can call it from an existing
pre-commit hook. It cannot read screenshots or judge rewritten prose, so
review public text yourself.

## A private repository for context

If you keep a context folder in a private GitHub repository, set the
project's `context_dir` to that folder and its `private_github_repository` to
the `owner/repository`. Run the commit or push from the folder's root. The
guard then checks the repository root, the single `origin` remote and every
push URL, and confirms through the `gh` CLI that the repository is private.
Only then may private context text go there. Credentials stay blocked. If
visibility is unknown or a remote changed, the guard refuses. Every other way
into the repository is refused with `private-repository-destination`: a
subfolder, a symlink to the folder, another spelling of its path, its `.git`
folder and a second working tree. From the root, a push that names another
remote or a URL is refused with `private-repository-push-arguments`. Register
the repository's root: when the folder you register is a subfolder of a
larger repository, every commit and push in that repository is refused.

`glow-up privacy` runs this check. A call an agent runs from that folder is
refused before it, with `private-path-egress`.

## Keep out of memory and out of this repository

- Credentials never belong in memory or in a prompt.
- Private context, transcripts, databases, backups and machine configuration
  never belong in a clone of this repository or in a bug report.
- Anyone who can read your files can read stored context. Protect your
  account, file permissions, backups and disk encryption.

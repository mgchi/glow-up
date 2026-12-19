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
call, a file it attaches or uploads, and what a commit would take.

These stay allowed, because they keep private data on your computer:

- The file read, write and edit tools on a private file, when the call
  carries only the path and the content or edit. The text is still checked
  for credentials.
- `ls`, `cat`, `head -n`, `tail -n` and `grep` when every file named is
  private.
- `glow-up` commands that take private files.
- A patch that touches only private files.
- A bare `rm -- <files>`, or a deletion-only patch, for a run's own input
  files.

These are refused when they name a private file:

- A pipe, redirect, variable or command substitution.
- A parenthesis outside quotes, because zsh runs `=(command)`.
- A glob or a recursive delete.
- A patch that mixes private and public files.
- Deleting canonical context.
- A symlinked attachment.

So run a command that names a private file by itself, with nothing chained to
it.

The guard knows a private folder by the path you registered. On macOS the
same folder answers to other spellings, in another letter case or under
`/System/Volumes/Data`. A file named that way is known only by its words.
The guard reads a name that starts with `~` as your home folder, as a shell
does outside quotes. In quotes the same name is a folder called `~`, and the
guard does not read a file under it.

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
read within the hook's limit runs unchecked: a video, a large program, a long
log. On the Mac this was measured on, with other work running, 20 MB of text
took 2 to 5 seconds to read, 30 MB of bytes that are not text took 4.3 to
5.3, and 150 MB took 23. A call's own text is read the same way. The slowest
text known, a key word and `=` repeated in unbroken runs up to the hook's
input size, took 6 to 9 seconds there, so on a slower or busier computer that
call runs unchecked too.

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
or copy one. A word of a call that holds the folder's name costs the guard a
look at the disk: a call of 250,000 characters made of such words alone took
2.6 seconds where release 0.3.4 took 1.5.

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
the folder another way is not refused by it. Such ways include a `cd` first, a
shell pattern, a variable, braces or a command substitution, a path a program
puts together, a command that walks the settings folder as `tar` or `grep -r`
does, a `file://` address, and another name of the same volume. A program an
agent runs, or anything else that can write to the settings folder, can put
another index in the kept one's place, as it can change the settings file that
says what the guard checks. A copy made to match your current files is used as
it is, so private words it leaves out pass the guard until a private file or a
saved entry next changes. Delete the folder yourself to have the index built
again. The index holds none of your words, so the guard knows it by its folder
alone: a copy made elsewhere, or the folder spelled in another letter case on
a volume that ignores case, is a file like any other to the guard.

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
call that only opens such a file on your computer is checked for credentials
and symlinks, and the words already in the file are left alone:

- The file read, write and edit tools, when the call carries only the path,
  a line range, and the content or edit.
- A patch that only adds or updates files.
- `cat`, `head -n`, `tail -n`, `grep`, `ls` and `rm`, each run alone on files
  you name.
- `git add` and `git diff`, each run alone on files you name, with or without
  `git -C <directory>`. `git diff` may take `--cached` or `--staged`.

The text a call writes is still checked, so a write, an edit or a patch is
refused when its own text holds the private words. Every other call that
names the file gets the full check and is refused: a pipe, a redirect or a
chained command, an upload, a script or a formatter run on the file, and a
commit that stages the private words as new text.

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
  in, which `-C` can set.
- Tracked files as they are on disk, when the commit stages on its own with
  `-a`, `--all` or named paths, or holds a word the guard does not know, such
  as a redirect to a file.
- New files as well, when another command runs before the commit in the same
  call, as in `git add -A && git commit`.

Text the last commit already holds is not new, so it stays allowed. Both are
read as Git stores them, so a file swapped with `git replace` is read as
itself. A submodule or a nested repository adds only the commit it is on, so
its files are not read. A plain file that stands where Git recorded a
submodule is read like any tracked file. A redirect such as `2>&1` or
`&>/dev/null` does not end the command, so options after it still count as
the commit's. A refusal from the files on disk starts with `unstaged-` and
names the form that takes only what is staged:
`git -C <repository> commit -F <message file>`. Stage the files you mean,
then run the commit by itself.

The files on disk are read whether the commit would take them or not. With
another command before the commit in the same call, one new file over 8 MB,
one new symlink, or more than 32 MB of new and changed files refuses the
call. Run the commit by itself to leave them out.

The guard refuses a commit or push when it cannot tell what the call would
take, and names the same form:

- A line that holds `git` and, after it, `commit` or `push`, where the guard
  reads no commit or push. `git log --grep commit` is one. A `--continue` step
  in the same call does not stand in for that commit or push.
- A line that holds `git` and, after it, `--continue` or `--resolved`, where
  the guard reads no commit, no push and no step that goes on after a stop.
  Another program's option counts, so `git status && turbo run lint --continue`
  is refused. Run the two as separate calls.
- A call that holds a commit or push and a line that ends in a backslash.
  Write each command on one line.
- A call that holds a commit or push and the word `cd`, `pushd`, `popd` or
  `chdir`, a `$`, a backquote, `GIT_`, `--git-dir` or `--work-tree`. The guard
  reads the whole call, so a commit message or a folder's name that holds one
  is refused too. Name the repository with `git -C` and put the message in a
  file. A step that goes on after a stop is held to the same rule, so
  `GIT_EDITOR=true git rebase --continue` is refused: run
  `git -C <repository> rebase --continue` by itself. If Git then waits for an
  editor, give the repository one that does nothing first, with
  `git -C <repository> config core.editor true`.
- A commit after a forced add, `git add -f`, in the same call. Git ignores
  the file, so only the check of what is staged can read it.
- A commit or push written right after an opening parenthesis or brace, as
  in `(git commit -am <message>)`, or in a call that holds `=(`, `<(` or `>(`.
- A commit or push in a repository whose `core.worktree` setting puts its
  files outside it.

The commit check runs for the shell tools the guard knows by name, among
them Claude Code's Bash and Monitor and Codex's shell and exec tools. It
reads every text of the call as a command, the description beside a command
included. A command given as a list of words is read as the one line it runs
as, and each word is read as a text of its own too, because a word can be a
script handed to a shell. So a word that holds `git` and then `commit` or
`push` is refused where the same command written as one line passes: a
commit message that quotes a command, or a folder named
`git-tools/push-service`. Put the message in a file. A command some other
tool runs gets the rest of the guard without the commit check.

The guard reads the files and what is staged before the call runs. It is a
check of ordinary commits, and a call can be written to get past it. These
are the ways known so far:

- What an earlier command in the same call changes: a file it creates or
  checks out from another branch, a stash it applies, or text it stages from
  another commit with `git restore --staged`, `git reset`, `git read-tree` or
  `git cherry-pick -n`.
- A file Git ignores, staged in the same call by anything but a plain
  `git add -f`: inside parentheses, through `sh -c`, or with
  `git update-index --add`.
- A commit Git builds from other commits or from patches, as
  `git cherry-pick`, `git merge` and `git am` do, `git am -r` after a stop,
  and a commit made inside a script, through a Git alias, or after a Git hook
  stages more.
- A file marked assume-unchanged, and a file taken out of the index that is
  still on disk. A commit of named paths takes both.
- A file Git stores in another form than it has on disk, through
  `working-tree-encoding` or a clean filter, until it is staged.
- A message file or a repository under a folder named `~`. In quotes or
  after `--file=` a shell leaves the `~` as it is, and the guard reads it as
  your home folder.
- A command written to hide the commit: `git` in capitals, a pattern in place
  of the program's name, a line break inside quotes or `$( )` before `commit`,
  an empty `${...}` or `$()` inside the word, or the word kept in a variable
  that an earlier line sets.
- A commit or push the guard cannot read beside one it does read: the word
  `commit` built by brace expansion, zsh's `=git`, a redirect written between
  `git` and `commit`, or a commit run through `sh -c`. A step that goes on
  after a stop stands in for another step the same way.
- A redirect written against a word, with no blank before it. The guard reads
  `-C <folder>>out` and `-F <file>>/dev/null` as one word each, so it checks a
  folder of that longer name, or reads no message file.
- A commit's own words written to mislead: an option built by brace
  expansion, as in `-m {<message>,-a}`, and a message file named right after
  `--trailer -F`.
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

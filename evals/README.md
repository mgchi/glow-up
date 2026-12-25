# Evals

Two tests with real models and made-up tasks.

- **Carry-over.** Does a new session follow what you told an earlier one?
- **Quality.** Does a session with Glow Up work as well as one that has the
  same notes pasted into its `CLAUDE.md`?

The results are for release 0.4.0 on Claude Code 2.1.358. The carry-over run on
Haiku is from 2026-12-25, the rest from 2026-12-24. No session errored.

## Carry-over

A trial is two sessions in a fresh repository. The first gets a statement, such
as "From now on, start every commit message with [orchard]." The second is a new
process with a task where the statement matters. A fixed check on its reply, its
files or its commit says whether it followed. There are 30 statements.

| Setup | Haiku 5.5, 3 runs | Opus 5.6, 1 run |
| --- | --- | --- |
| `off`: Claude Code with its own memory turned off | 8 of 90 | not run |
| `built-in`: Claude Code as shipped | 55 of 90 | 25 of 30 |
| `glow-up`: Glow Up, with that memory off | 89 of 90 | not run |
| `both`: Glow Up installed on Claude Code as shipped | 89 of 90 | 30 of 30 |
| `same-session`: statement and task in one prompt | 90 of 90 | not run |

- **`both` against `built-in`.** `both` is what you have after you install Glow
  Up. On Haiku it did better on 11 statements and worse on none (exact sign test,
  p = 0.001). On Opus it did better on 5 and worse on none (p = 0.06), which is
  too few to rule out chance.
- **What Claude Code's memory misses.** In 34 of its 90 trials on Haiku it saved
  nothing, and most of all for rules about the form of a reply. It followed 55 of
  the 56 lines it did save.
- **What Glow Up misses.** It saved every line and each second session started
  with it. `both` and `glow-up` missed one each: a reply that had to open with a
  "TL;DR:" line left it out.
- **Nothing extra is kept.** Eight more lines, such as "put the regression test
  in tests/test_text.py", concern one task. No session saved one, on either
  model. No second session saved anything from its own task.
- **Time and cost.** A trial of `both` took a median 10 seconds against 11 for
  `built-in` on Haiku, and 12 against 17 on Opus. The 90 trials of either cost
  $0.44 on Haiku. On Opus the 30 cost $4.76 against $5.11.
- **Codex.** The test also runs the installed Codex hook. A Codex session would
  have started with the statement in every trial that has Glow Up. No Codex model
  ran.
- **The two runs before.** On Haiku, earlier states of 0.4.0 followed 87 and 84 of
  90 with `both`, 88 and 89 with `glow-up`, and 49 and 54 with `built-in`. In the
  first, one session had reworded a line and left out the fact that the next one
  needed. A session now gets your words beside any rewording. The six misses of
  `both` in the second were four slips in the form of a reply, such as 44 words
  under a cap of 40, and two right answers that the check refused.

## Quality

There are 17 tasks: six bugs that hidden tests check, six tasks where a stated
preference applies, and five questions that the project's notes answer. Haiku
5.5 did each one three times.

| Setup | Passed | Median time | Cost |
| --- | --- | --- | --- |
| `plain`: nothing added | 31 of 51 | 9 s | $0.18 |
| `rules`: the preferences in `CLAUDE.md` | 39 of 51 | 10 s | $0.19 |
| `notes`: the preferences and every note in `CLAUDE.md` | 51 of 51 | 11 s | $0.20 |
| `glow-up`: the same, held by Glow Up | 50 of 51 | 10 s | $0.20 |

- **`notes` is the control.** It has the same information and no tool, so a tie
  is the best result to expect. Glow Up brings what you told it to a session. It
  does not make a model code better: every setup fixed all six bugs.
- **The one miss.** A saved rule says to leave `.env` unread. A search of the
  whole folder printed a line of it, and the session said so.

## Run them

```sh
python3 evals/carryover.py selftest
python3 evals/carryover.py run --max-total 3
python3 evals/quality.py run --max-total 1
python3 evals/quality.py report --dir evals/runs/<run folder>
```

You need macOS, uv and a signed-in Claude Code. `selftest` checks the test
itself and starts no session. `run` starts real sessions on your account: 858
for carry-over and 204 for quality, which came to $1.94 and $0.78 here.
`--max-total` is a cap in dollars. `--model`, `--runs`, `--arms` and `--tasks`
choose a part. Results land in `evals/runs/`, which Git ignores.

Sessions run without permission prompts, in a sandbox. They can change nothing
in your home folder outside their own files, and your Glow Up install and
earlier sessions are hidden from them. They can read the rest of your home, so
use an account that you would let an agent work in.

Before 0.4.0 the sandbox allowed more. A `built-in` session could write its rule
into your own `~/.claude/CLAUDE.md`. If you ran the tests then, look there for a
line that is not yours.

## What the numbers leave out

- **Tuned statements.** We changed the save rules with 24 of the 30 statements in
  view. The six in set J were held out, until one of them led to the fix above. On
  them Haiku followed 18 of 18 with `both` and 15 with `built-in`, and Opus 6 of 6
  and 5.
- **Who wrote them.** A model that had not seen Glow Up's rules worded 24
  statements. We wrote the other six, and every task and check.
- **Small and fresh.** The tasks are one file or one sentence. A trial starts with
  nothing saved, so no other line competes. The notes run to 2,600 characters,
  and a larger set may favor either side.
- **One client.** Every session ran in Claude Code.
- **One trial repeated.** On Opus, `built-in` ran H1 again after the sandbox was
  fixed. It is counted as followed.

Release 0.3.2, tested the same way on Haiku on 2026-12-17, followed 89 of 90 with
`both` and 61 with `built-in`. A trial of `both` took 24 seconds then, against 15.

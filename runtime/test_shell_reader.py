"""The reader against the shells a client runs: what it says a program gets is what a stand-in for that program got."""

import os
import random
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from shell_reader import UNKNOWN_FOLDER, Placed, in_order, read_script

SHELLS = [shell for shell in map(shutil.which, ("bash", "zsh")) if shell]

# `say` is a stand-in that writes down the folder it ran in and its words.
READ_ALIKE = [
    "say plain words", "say 'two words' \"two words\" two\\ words", "say a'b'\"c\"\\d", "say '' \"\"", "say 'it'\\''s' \"it's\"",
    "say \"a \\\"b\\\" \\$HOME \\\\ \\n\"", "say 'a$|b' \"a$|b\" a$", "say '#' \\# a#b # not a word", "say one # it's a note\nsay two",
    "say é 'line one\nline two' \"line one\nline two\"", "say one \\\n  two \\\n  three", "say \"a\\\nb\"", "say HEAD~1 a=b a:b x~y +1 @x %1 -- --a=b",
    "say one; say two && say three || say four\nsay five", "say one | say two |& say three", "say one & say two", "say one &&\nsay two |\n\n say three",
    "say one 2>&1 >/dev/null", "say one >out.txt two", "say one 2> 'out file' >>out.txt", "say a1>out.txt 'a'1>out.txt '2'>out.txt", "say one &>out.txt; say two >&2 3",
    "X=1 say one", "X='a b' Y=$HOME say one", "X=1; say two", "say $HOME one", "say \"$HOME/a\" \"${HOME}\" ${HOME##*/} \"$?\" one", "say *.md one", "say o?e {a,b} [ab] one",
    "say HEAD^ one", "say a=~/x b:~ a==b", "say \"$(say inner)\" outer", "say $(say inner | say more) outer", "(say one; say two) && say three", "(say one | (say two))", "say \"$(say 'a)b' \")\")\" one",
    "say <<'EOF' one\nit's $5 `x` \\\nEOF\nsay two", "say <<EOF\nplain text\nEOF", "say <<-EOF\n\ttext\n\tEOF\nsay two", "say <<A <<'B' && say two\na\nA\nb\nB\nsay three", "say <<< \"it's\" one",
    "say -m \"$(cat <<'EOF'\nit's (one) \"two\" $5\n\nlast\nEOF\n)\" one", "if say one; then say two; else say three; fi", "for x in a b; do say one; done; say two", "while say one; do say two; break; done",
    "! say one", "time say one", "{ say one; say two; }", "{ say one; } | say two", "set -e; say one", "say ~ ~/a '~x'",
    "cd one && say here", "cd one; say here; cd ..; say there", "cd one || say here", "cd missing || say here", "say one; cd one && say here", "say one; cd one; say here", "(cd one; say here); say there",
    "cd one | say here; say there", "cd 'two words' && say here; cd ../one && say there", "cd one/../one/inner && say here", "cd link && say here", "cd link/.. && say here", "cd one && say here & say there",
    "true || cd one && say here", "if cd one; then say here; fi; say there", "for x in 1; do cd one; done; say here", "cd \"$HOME/one\" && say here", "cd ~/one && say here", "cd && say here", "cd one two; say here",
    "for x in 1 2; do say here; cd one; done", "while say here; do cd one || break; done", "while cd one && say here; do say there; done","cd \"$X\" && cd one && say here", "say <<EOF\nplain \\t text \\x\nEOF", "say one {} two }x x}", "{ say one; } > out.txt; say two",
    "cd - ; say here", "cd one && (cd inner && say here) && say there", "cd one >/dev/null && say here", "pushd one >/dev/null; say here", "cd one\nsay here", "for x in 1 2; do cd .. && say here; done", "cd ./one && say here", "! cd one; say here",
]

# Shells differ on these, or run something in them that the words do not show.
NOT_READ = [
    "say `say inner`", "say $'a\\tb'", "say $\"a\"", "((1 + 2))", "say $((1 + 2))", "say =(say inner)", "say <(say inner)", "say *(e:'say inner':)", "say one;; say two", "say 'one", "say \"one",
    "say (one)", "say one)", "(say one", "say <<EOF\nno end", "say <<EOF\n$(say inner)\nEOF", "say <<EOF\na\\\nb\nEOF", "say one >! out.txt", "say one >&| out.txt", "say one &| say two", "say one &! say two",
    "say one 12>out.txt", "sa\\\ny one", "say o\\\nne", "say one \\", "$(case x in x) say one;; esac)", "$(say one # note\n)", "$(say <<EOF\na\nEOF\n)", "say\x01 one", "say one > ", "&& say one", "say one && ; say two",
    "say <<EOF $(say one\n)\na\nEOF", "say ${HOME:-$(say inner)}", "say ${(e)HOME}", "say one | | say two", "say <<'A B'\nx\nA B", "say one\r\nsay two",
    "{ say one } always { say two }", "if { say one } say two", "{ say one }; say two", "say <<EOF\na \\\\ b\nEOF",
    "say \"$(case x in x) say one;; esac)\"", "say <<'EOF' | (say one\nEOF\nsay two)\nsay three\nEOF", "(say one) say two", "say one <<'EOF'",
]


class ShellReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        programs = self.root / "programs"
        programs.mkdir()
        stand_in = programs / "say"
        stand_in.write_text("#!/bin/sh\nprintf '%s\\0' \"$(pwd -P)\" \"$#\" \"$@\" >> \"$SAID/$$\"\n")
        stand_in.chmod(0o755)
        (programs / "cat").symlink_to(shutil.which("cat"))
        self.home = self.root / "home"
        for folder in ("one/inner", "one/one", "two words", "elsewhere/real", "-"):
            (self.home / folder).mkdir(parents=True)
        (self.home / "link").symlink_to(self.home / "elsewhere/real", target_is_directory=True)
        for name in ("a.md", "b.md", "one/inner/c.md"):
            (self.home / name).write_text("")
        changed = patch.dict(os.environ, {"HOME": str(self.home), "PWD": str(self.home)})
        changed.start()
        self.addCleanup(changed.stop)
        self.environment = {"PATH": str(programs), "HOME": str(self.home), "PWD": str(self.home)}

    def ran(self, shell: str, text: str, name: str) -> list[tuple[Path, list[str]]]:
        """The folder and words of every `say` a shell ran for the text."""
        said = self.root / name
        said.mkdir()
        options = ["-f"] if shell.endswith("zsh") else []
        # The last line waits for what the text left running.
        subprocess.run([shell, *options, "-c", f"{text}\nwait"], cwd=self.home, env=self.environment | {"SAID": str(said)},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
        found = []
        # Each process writes a file of its own. In one file, two that run at once could mix their words.
        for written in said.iterdir():
            fields = written.read_text().split("\0")[:-1]
            while fields:
                count = int(fields[1])
                found.append((Path(fields[0]), fields[2:2 + count]))
                fields = fields[2 + count:]
        return found

    def each_run(self, texts: list[str]) -> list[tuple[str, str, list[tuple[Path, list[str]]]]]:
        pairs = [(shell, text) for text in texts for shell in SHELLS]
        with ThreadPoolExecutor(8) as pool:
            runs = pool.map(lambda numbered: self.ran(*numbered[1], f"said-{numbered[0]}"), enumerate(pairs))
            return [(shell, text, run) for (shell, text), run in zip(pairs, runs)]

    def names(self, placed: Placed, folder: Path, words: list[str]) -> bool:
        """Whether a command as it was read is the one that ran. Any words may stand for one only the shell can know."""
        if placed.words[:1] != ["say"] or placed.folder not in (UNKNOWN_FOLDER, folder) and placed.folder.resolve() != folder:
            return False
        read = placed.words[1:]
        if None not in read:
            return read == words
        first, last = read.index(None), len(read) - 1 - read[::-1].index(None)
        after = read[last + 1:]
        return len(words) >= first + len(after) and words[:first] == read[:first] and words[len(words) - len(after):] == after

    @unittest.skipUnless(SHELLS, "Requires bash or zsh")
    def test_every_program_a_shell_runs_is_read_with_its_words_and_folder(self) -> None:
        for shell, text, runs in self.each_run(READ_ALIKE):
            with self.subTest(shell=shell, text=text):
                script = read_script(text)
                self.assertIsNotNone(script)
                read = in_order(script, self.home)
                for folder, words in runs:
                    self.assertTrue(any(self.names(placed, folder, words) for placed in read), (folder, words, read))

    def test_a_command_run_for_certain_is_read_in_full(self) -> None:
        def read(text: str) -> list[tuple[list[str | None], str]]:
            home = str(self.home)
            return [(placed.words, "?" if placed.folder == UNKNOWN_FOLDER else str(placed.folder).removeprefix(home).lstrip("/"))
                    for placed in in_order(read_script(text), self.home)]

        self.assertEqual(read("cd one && say 'two words' $HOME \\\n  --a=b # note"), [(["cd", "one"], ""), (["say", "two words", None, "--a=b"], "one")])
        self.assertEqual(read("X=1 say one 2>&1 | say two"), [(["say", "one"], ""), (["say", "two"], "")])
        self.assertEqual(read("(cd one; say here); say there"), [(["cd", "one"], ""), (["say", "here"], "one"), ([], ""), (["say", "there"], "")])
        # A path is read from a word, where a `~` in quotes is no home folder.
        self.assertEqual(read("say '~/a'"), [(["say", None], "")])
        for text in ("cat a.md; ls | head -3; cd one; say here", "pwd\ncd one\nsay here", "echo one && cd one; say here"):
            with self.subTest(text=text):
                self.assertEqual(read(text)[-1], (["say", "here"], "one"))
        for text in ("cd; say here", "cd one; cd; say here"):
            with self.subTest(text=text):
                self.assertEqual(read(text)[-1], (["say", "here"], ""))
        for text in ("say one; ls; cd one; say here", "cd link/.. && say here", "cd missing; say here", "cd \"$X\"; say here", "pushd one; say here", "say one; cd one; say here", "true || cd one && say here",
                     "say one; cd one; cd .. && say here", "! say one\ncd one && say here", "if say one; then cd one; fi; say here", "say one | cd one; say here",
                     "for name in a; do cd one; done; say here", "cd one && cd missing; say here"):
            with self.subTest(text=text):
                self.assertEqual(read(text)[-1], (["say", "here"], "?"))
        message = read_script("say -m \"$(cat <<'EOF'\nfirst\n\nit's last\nEOF\n)\"")
        self.assertEqual((message.commands[0].words, message.in_words), (["say", "-m", "first\n\nit's last"], ["first\n\nit's last\n"]))

    def test_a_text_that_shells_may_read_in_two_ways_is_not_read(self) -> None:
        for text in NOT_READ:
            with self.subTest(text=text):
                self.assertIsNone(read_script(text))

    @unittest.skipUnless(SHELLS, "Requires bash or zsh")
    def test_random_commands_hold_no_program_that_was_not_read(self) -> None:
        pick = random.Random(20261223)
        parts = ["say a", "say 'b c'", 'say "d $HOME"', "cd one", "cd ..", "cd 'two words'", "cd missing", "true", "false", "say $(say e)", '"$(cat <<\'EOF\'\nsay x\nEOF\n)"', "(cd one; say f)", "say g >out.txt",
                 "X=1 say h", "if true; then say i; fi", "say <<'EOF'\nj\nEOF\n", "! say k", "{ say l; }", "say \\\n m", "say n # say o"]
        joins = [" && ", " || ", "; ", "\n", " | ", " & ", "&&", ";", "|", " |& "]
        signs = ["'", '"', "\\", "$", "`", "(", ")", "{", "}", "<", ">", "|", "&", ";", "#", "~", "=", "!", "*", " ", "\n", "\\\n", "$(", "<<", "1"]
        texts = []
        for _ in range(500):
            text = "".join(pick.choice(parts) + pick.choice(joins) for _ in range(pick.randint(1, 4))) + pick.choice(parts)
            for _ in range(pick.choice([0, 0, 1, 2])):
                at = pick.randrange(len(text))
                text = text[:at] + pick.choice(signs) + text[at + pick.randint(0, 1):]
            texts.append(text)
        readable = {text: read for text in dict.fromkeys(texts) if (read := in_order(read_script(text), self.home))}
        self.assertGreater(len(readable), 100)
        for shell, text, runs in self.each_run(list(readable)):
            for folder, words in runs:
                with self.subTest(shell=shell, text=text):
                    self.assertTrue(any(self.names(placed, folder, words) for placed in readable[text]), (folder, words, readable[text]))


if __name__ == "__main__":
    unittest.main()

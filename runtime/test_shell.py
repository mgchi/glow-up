"""Runs small scripts in bash, and checks that the reader knows every folder and word that they used."""

import re
import subprocess
from itertools import product

from shell import Shell
from test_support import Sandbox

# `rec` writes down the folder it runs in and its words, and `hidden` stands only where no shell sees a command.
RECORDER = 'rec() { echo "$PWD: $*" >> "$LOG"; }; export -f rec\n'
SCRIPTS = (
    # The folder that each command runs in.
    'cd one && rec a; cd ..; rec b; cd - >/dev/null; rec c; cd; rec d',
    'cd missing || rec a; cd one/deep && cd ../../two && rec b || rec c; rec d',
    '! cd one || rec a; ! cd missing && rec b; ! cd deep | cd .. || rec c',
    '(cd one; rec a); rec b; { cd two; }; rec c',
    'if cd missing; then rec a; else rec b; fi; if cd one && false; then rec c; elif rec d; then rec e; fi; rec f',
    'for name in one two; do (cd "$name" && rec a); done; for n in 1 2 3; do rec b; cd ..; done; rec c',
    'while cd one; do rec a; done; rec b; cd ..; until cd two; do cd ..; done; rec c',
    'visit() { cd one; rec a; }; rec b; visit; rec c',
    'cd one | cd two; rec a; cd one | cat; rec b; cd two & wait; rec c',
    'pushd one >/dev/null; rec a; pushd ../two >/dev/null; rec b; popd >/dev/null; rec c',
    'case two in one) cd one;; two) cd two; rec a;; esac; rec b',
    'if true; then go() { cd ..; }; else go() { cd; }; fi; cd one; go; rec a; go() { rec b; cd ../two; }; cd one; go; rec c',
    'say() { rec "$1" "$2"; }; say a "b c"; cd one; say d e; function tell { (cd ../two; rec "$*"); }; tell f; rec g',
    'cd one; cd "$(pwd)/deep"; rec "$(pwd)"; cd "$(git rev-parse --show-toplevel)"; rec a',
    'cd "$PWD/one"; rec a; where=deep; cd "$where"; rec b "$PWD"; cd ~; rec c',
    'cat <(cd one; rec a); x=$(cd two && rec b; echo ../one); cd "two"; rec c; x="$(cd ..; rec d)"',
    # The commands that another one runs.
    "bash -c 'cd one; rec a'; rec b; eval 'cd two; rec c'; rec d; line='rec e'; eval \"$line f\"",
    "bash <<'EOF'\ncd one\nrec a\nEOF\nrec b; echo 'rec c' | bash; printf 'cd two; rec d' > run.sh; bash run.sh",
    'x=1 rec a; time rec b; command rec c; `rec d`; ! rec e; { rec f; } > /dev/null 2>&1; rec g & wait; rec h|cat',
    # The words of each command.
    'rec a"b c"\'d e\'f\\ g "it\'s" \'"\' \\" "\\$q" \'$q\' a#b \\#',
    'v=one; w="two  three"; rec "$v" "${v}x" ${v}/y "$w" "$v$w"; for a in 1 2; do for b in 3 4; do rec "$a-$b"; done; done',
    'rec {a,b}.md x{1,2}y{3,4} {a} "{a,b}"; rec one \\\n  two \\\n  three; rec "a\\\nb"',
    "rec a # rec hidden; it's\nrec b '# c'; rec c;rec d&&rec e",
    "rec a <<EOF\nrec hidden; it's \"\nEOF\nrec b <<-'END' > /dev/null\n\trec hidden $(\n\tEND\nrec c <<< 'rec hidden'; rec d <<A; rec e <<B\nrec hidden\nA\nrec hidden\nB\nrec f",
    "echo 'rec hidden' > /dev/null; echo \"; rec hidden\" > /dev/null; [[ rec == hidden ]]; : 'rec hidden' \\; rec hidden; rec a",
    'for name in hidden; do : "$name"; done; for name in a b; do rec "$name"; done; two="c d"; rec $two; for name in $two; do rec "$name"; done',
    'run() { "$@"; }; run rec a; read -r line <<< "b c"; rec "$line"; bash -c \'rec "$1"\' _ "d e"',
    "cat > /dev/null <<'EOF'\nrec hidden\n  EOF\n\tEOF\nrec hidden\nEOF\nrec a; cat > /dev/null <<-EOF\n\trec hidden\n  EOF\n\tEOF\nrec b",
    'list=(a "b c" d); for item in "${list[@]}"; do rec "$item"; done; (( 1 < 2 )) && rec x; n=$((1+2)); rec y; for last in 1 2; do last=z; done; rec "$last"',
)


class ReaderTests(Sandbox):
    def test_it_knows_what_bash_does(self) -> None:
        for place in ('one/deep', 'two'):
            (self.app / place).mkdir(parents=True)
        log = self.home / 'log'
        for script in SCRIPTS:
            with self.subTest(script=script):
                log.write_text('')
                done = subprocess.run(['bash', '-c', RECORDER + script], cwd=self.app, env={'HOME': str(self.home), 'PATH': '/usr/bin:/bin', 'LOG': str(log)},
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
                ran = log.read_text().splitlines()
                self.assertTrue(ran, done.stderr)
                read = Shell(script, str(self.app), re.compile('rec'))
                known = {f'{folder}: {" ".join(words)}' for command in read.runs if command.program == 'rec' for folder in command.folders
                         for words in product(*(read.expand(word, folder) for word in command.words))}
                self.assertEqual([line for line in ran if line not in known], [], known)
                self.assertNotIn('hidden', ' '.join(known))

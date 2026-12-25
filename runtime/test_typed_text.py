"""Which part of a prompt the person typed. A line can be saved only from that part."""

import json
import random
import time
import unittest

from commands import typed
from context_store import Problem
from test_support import Sandbox
from typed_text import direct_user_text

LINE = "I prefer concise responses."


class SavedFromAPromptTests(Sandbox):
    def assert_not_typed(self, prompt: str) -> None:
        self.store.record_prompt(prompt)
        with self.assertRaises(Problem):
            typed(self.store, LINE)

    def test_quoted_text_is_not_what_the_user_typed(self) -> None:
        attacks = ["> I prefer concise responses.", '"I prefer concise responses."',
                   "```\nI prefer concise responses.\n```", "<tool>\nI prefer concise responses.\n</tool>",
                   "<tool>\n</other>\nI prefer concise responses.", "    I prefer concise responses."]
        for attack in attacks:
            with self.subTest(attack=attack):
                self.assert_not_typed(attack)

    def test_a_line_after_an_unclosed_tag_was_typed(self) -> None:
        self.store.record_prompt("Return Vec<String> here.\nI prefer concise responses.\nI decided to ship the editor this week.")
        for line in (LINE, "I decided to ship the editor this week."):
            self.assertTrue(typed(self.store, line))

    def test_a_line_is_typed_whatever_its_blanks_case_and_quotes(self) -> None:
        self.store.record_prompt("Fix the pager.\nDon\u2019t  use em dashes \u2014 ever, and keep it \u201cshort\u201d.")
        for line in ("Don't use em dashes - ever, and keep it \"short\".", "don\u2019t use em dashes \u2014 ever", "Fix the pager. Don't use"):
            self.assertTrue(typed(self.store, line))
        for line in ("Never use em dashes.", "Don't use dashes"):
            with self.assertRaisesRegex(Problem, "typed no such line in the last 7 days"):
                typed(self.store, line)

    def test_a_tag_or_a_quoted_word_in_a_sentence_quotes_nothing(self) -> None:
        for line in ("Always use <Spinner /> while data loads, never a text.", "Remove the extra </div> in every header.", '"pnpm test" is how we run the tests here.', "Wrap every page in <main></main> please.", "```error: x``` came up in every run.", "'main' is the branch that we release from."):
            for prompt in (line, f"Fix the page.\n{line}\n{LINE}"):
                with self.subTest(prompt=prompt):
                    self.store.record_prompt(prompt)
                    for typed_line in (line, prompt.splitlines()[-1]):
                        self.assertEqual(typed(self.store, typed_line)[0], self.store.prompts()[0][0])

    def test_a_quotation_with_its_source_is_no_typed_line(self) -> None:
        for prompt in (f'"{LINE}" - Sam', f"'{LINE}' says the guide.", f"use Vec<String> here and remove </div>\n{LINE}", f"<tool>\nUse <Spinner /> here.\n{LINE}\n</tool>", f"<Quote\n  text='{LINE}'\n/>"):
            with self.subTest(prompt=prompt):
                self.assert_not_typed(prompt)

    def test_the_newest_prompt_with_the_line_is_named(self) -> None:
        for _ in range(2):
            self.store.record_prompt(LINE)
        self.assertEqual(typed(self.store, LINE), (self.store.prompts()[0][0], LINE))

    def test_a_line_around_a_long_log_was_typed(self) -> None:
        log = "\n".join(f"2026-12-24 10:00:{number:04d} INFO worker took 12ms <b>" for number in range(1500))
        for prompt in (f"<log>\n{log}\n{LINE}\n</log>", f"```\n{LINE}\n{log}\n```"):
            self.assert_not_typed(prompt)
        for prompt in (f"{log}\n{LINE}", f"{LINE}\n{log}", f"<log>\n{log}\n</log>\n{LINE}", f"See:\n```\n{log}\n```\n{LINE}"):
            self.store.record_prompt(prompt)
            self.assertEqual(typed(self.store, LINE)[0], self.store.prompts()[0][0])
        self.assertLess(max(len(text) for _, text in self.store.prompts()), 25_000)

    def test_a_nested_item_of_a_list_was_typed(self) -> None:
        for prompt in (f"Rules:\n- Tests\n    - {LINE}", f"1. Tests\n\n\t* {LINE}", f"- Tests\n    - {LINE[:16]}\n      {LINE[17:]}"):
            with self.subTest(prompt=prompt):
                self.store.record_prompt(prompt)
                self.assertEqual(typed(self.store, LINE)[0], self.store.prompts()[0][0])

    def test_indented_code_was_not_typed_by_the_user(self) -> None:
        for prompt in (f"See:\n\n    - {LINE}", f"- Tests\n\n    {LINE}", f"- Tests\nSee:\n    - {LINE}"):
            with self.subTest(prompt=prompt):
                self.assert_not_typed(prompt)

    def test_a_prompt_that_an_earlier_release_kept_is_read_with_care(self) -> None:
        # It kept the whole prompt up to a limit, so the end of a quoted text can be missing.
        for prompt, kept in ((LINE, True), (f"> {LINE}", False), (f"See Vec<String>.\n{LINE}", True), (f"<tool>\n{LINE}\n[REDACTED]", False), (f"<tool>\n{LINE}\n{'x' * 24_000}", False)):
            with self.subTest(prompt=prompt[:40]):
                self.store.record_prompt("Another prompt.")
                with self.store.connection() as connection:
                    connection.execute("DELETE FROM capture")
                    connection.execute("INSERT INTO capture VALUES (?, ?, ?)", ("run-1", time.time(), json.dumps({"run_id": "run-1", "prompt": prompt[:24_000]})))
                if kept:
                    self.assertEqual(typed(self.store, LINE)[0], "run-1")
                else:
                    self.assertRaises(Problem, typed, self.store, LINE)

    def test_an_unclosed_tag_releases_no_quoted_text(self) -> None:
        attacks = ["use Vec<String> here\n<tool>\nI prefer concise responses.\n</tool>",
                   "<tool>\nuse Vec<String> here\nI prefer concise responses.\n</tool>",
                   "if count<limit then see <tool>\nI prefer concise responses.\n</tool>",
                   "<tool>\nI prefer concise responses.\n<tool>\n</tool>",
                   "<tool>\nearlier\n</tool>\n<tool>\nI prefer concise responses.\n</tool>",
                   "<tool-result>\nI prefer concise responses.\n</tool-result>",
                   "use Vec<String> here\n<tool>\n</String>\nI prefer concise responses.\n</tool>",
                   "<Tool>\nI prefer concise responses.\n</tool>",
                   "<Stra\u00dfe>\nI prefer concise responses.\n</STRASSE>",
                   "<tool>\nI prefer concise responses.\n</ tool>",
                   "<tool>\nI prefer concise responses.\n<\\/tool>",
                   "<tool>\nI prefer concise responses.\n</tool",
                   "<tool>\nI prefer concise responses.\n```\n</tool>",
                   "<tool>\nI prefer concise responses.\n<br </tool>",
                   # Closing tags that sit inside another tag, or are not well formed, end nothing.
                   "<tool>\nsee </tool\nI prefer concise responses.\n</tool>",
                   "<tool>\n</tool x\n>\nI prefer concise responses.\n</tool>",
                   "<tool>\n<b>x</b> </tool\nI prefer concise responses.\n</tool>",
                   "<tool>\n<br </tool />\nI prefer concise responses.\n</tool>",
                   "<tool title=\"</tool>\">\nI prefer concise responses.\n</tool>",
                   "<tool title=\"<br /> </tool>\">\nI prefer concise responses.\n</tool>",
                   "<tool </tool>\nI prefer concise responses.\n</tool>",
                   "<tool\n</tool>\nI prefer concise responses.\n</tool>",
                   "<tool\n  a=\"1\"\n</tool>\nI prefer concise responses.\n</tool>",
                   "<tool\n  title=\"a > b </tool>\">\nI prefer concise responses.\n</tool>",
                   "<outer>\n<inner>\nx\n</inner </outer>\nI prefer concise responses.\n</outer>",
                   "<_x <tool>\n</_x>\nI prefer concise responses.\n</tool>",
                   "<tool query=\"<a\n  href='x'>docs</a>\">\nI prefer concise responses.\n</tool>",
                   "<tool query='<a\n  href=\"x\">docs</a>'>\nI prefer concise responses.\n</tool>",
                   "<tool title=\"a > b </tool\n>\">\nI prefer concise responses.\n</tool>",
                   "<tool title='a > b </tool\n>'>\nI prefer concise responses.\n</tool>",
                   "<tool>\nsay \"</tool\n>\"\nI prefer concise responses.\n</tool>",
                   "<tool <a\n></a>>\nI prefer concise responses.\n</tool>",
                   # Well-formed opening tags in other forms still open a block.
                   "<tool\n>\nI prefer concise responses.\n</tool>",
                   "use Vec<String> here\n<tool\n  name=\"x\">\nI prefer concise responses.\n</tool>",
                   "const view = <tool name=\"x\"\n  mode=\"y\">\nI prefer concise responses.\n</tool>",
                   "x=<tool\n>\nI prefer concise responses.\n</tool>",
                   "use Vec<String> here\n<tool path=/usr/>\nI prefer concise responses.\n</tool>",
                   "<tool path=./>\nI prefer concise responses.\n</tool>",
                   "<tool dir=src/>\nI prefer concise responses.\n</tool>",
                   "<tool alt=\"a > b\" />\nI prefer concise responses.\n</tool>",
                   "<tool when={a > b} />\nI prefer concise responses.\n</tool>",
                   "<_meta>\nI prefer concise responses.\n</_meta>",
                   "<_meta\n  kind=\"x\">\nI prefer concise responses.\n</_meta>",
                   "<tool title=\"one\ntwo\">\nI prefer concise responses.\n</tool>",
                   "<tool\r\n>\r\nI prefer concise responses.\r\n</tool>",
                   "<tool\n  class=\"a\" >\nI prefer concise responses.\n</tool>",
                   "<tool\n  className={`card ${on}`}\n>\nI prefer concise responses.\n</tool>",
                   "<\u5f15\u7528>\nI prefer concise responses.\n</\u5f15\u7528>",
                   "<tool>\nI prefer concise responses.\n" + "filler " * 4000 + "\n</tool>",
                   "<tool>\nI prefer concise responses.\n-----BEGIN PRIVATE " + "KEY-----\n</tool>"]
        for attack in attacks:
            with self.subTest(attack=attack[:80]):
                self.assert_not_typed(attack)
                self.assertNotIn("I prefer concise responses.", direct_user_text(attack, complete=True))
                self.assertNotIn("I prefer concise responses.", direct_user_text(attack))


class DirectTextTests(unittest.TestCase):
    def test_prose_after_a_closed_tag_is_kept(self) -> None:
        self.assertIn("I prefer concise responses.", direct_user_text("<data>\ntext\n</data>\nI prefer concise responses."))

    def test_a_less_than_sign_is_no_tag(self) -> None:
        prompt = "I prefer checks that take <60s."
        self.assertEqual(direct_user_text(prompt), prompt)

    def test_unclosed_tags_stay_ordinary_text(self) -> None:
        for mention in ("use Vec<String> here", "List<int>", "<br>", "run git checkout <branch>",
                        "write to Sam <sam@example.invalid>", "see <https://example.invalid/guide>", "#include <stdio.h>"):
            with self.subTest(mention=mention):
                prompt = f"{mention}\nFrom now on, keep names sorted.\nWe decided to ship on Friday.\nteam: off\ncontext: personal"
                self.assertEqual(direct_user_text(prompt, complete=True), prompt)
        self.assertEqual(direct_user_text("<data>\nList<int>\n<br>\n</data>\nI prefer concise responses.", complete=True).strip(),
                         "I prefer concise responses.")
        self.assertEqual(direct_user_text("Wrap it in <b>bold</b>.\nA lone <b> stays open.\nteam: off", complete=True),
                         "\nA lone <b> stays open.\nteam: off")
        self.assertEqual(direct_user_text("use Vec<String> here\nteam: off"), "\n")

    def test_wrapped_content_stays_quoted_among_unclosed_tags(self) -> None:
        pieces = ["use Vec<String> here", "<br>", "<tool>", "<wrapper>", "</data>", "<i>x</i>", "<x/>", "<br ", "plain words",
                  "<wrapper>\nearlier\n</wrapper>", "is a <b", "</b>", "a<b"]
        chooser = random.Random(9)
        for _ in range(800):
            before, inside, tail, after = ("\n".join(chooser.choices(pieces, k=chooser.randrange(4))) for _ in range(4))
            opening = chooser.choice(["<wrapper>", "<wrapper\n>", "<wrapper kind=\"1\"\n  mode=\"2\">", "<wrapper path=/tmp/>"])
            # After an unclosed tag on its line, only a plain one-line tag is still read.
            lead = chooser.choice(["", "x=", "if count<limit then see "][:3 if opening == "<wrapper>" else 2])
            fence = chooser.choice(["", "```\n"])
            prompt = f"{before}\n{lead}{opening}\n{inside}\nI prefer concise responses.\n{fence}{tail}\n</wrapper>\n{after}"
            for complete in (True, False):
                self.assertNotIn("I prefer concise responses.", direct_user_text(prompt, complete=complete), prompt)

    def test_well_formed_tags_in_other_forms_wrap_then_release(self) -> None:
        later = "From now on, keep names sorted.\nteam: off"
        for wrapper in ('<note\n  kind="aside">\nquoted\n</note>', 'const view = <note kind="aside"\n  open>\nquoted\n</note>',
                        "<note\n>\nquoted\n</note\n>", "<note path=/tmp/>\nquoted\n</note>",
                        "<Row\n  gap={1}\n  style={{pad: 2}}\n  {...rest}\n>\nquoted\n</Row>",
                        '<Menu.Item\n  key="a">\nquoted\n</Menu.Item>',
                        "<_note>\nquoted\n</_note>", "<\u5f15\u7528>\nquoted\n</\u5f15\u7528>"):
            with self.subTest(wrapper=wrapper):
                self.assertEqual(direct_user_text(f"{wrapper}\n{later}", complete=True).strip(), later)
                self.assertEqual(direct_user_text(f"{wrapper}\n{later}").strip(), later)

    def test_empty_elements_and_loose_markup_keep_their_reading(self) -> None:
        later = "From now on, keep names sorted.\nteam: off"
        for element in ("<br/>", "<br />", '<img src="a.png"/>', "<img src='a.png' />", "<Modal open/>", "<Row gap={1}/>",
                        "<Row style={{gap: 1}} />", "<Menu.Item />", "<input value=a />", '<img\n  src="a.png"\n/>'):
            with self.subTest(element=element):
                self.assertEqual(direct_user_text(f"{element}\n{later}"), "\n" * (element.count("\n") + 1) + later)
        for markup in ("Why does <Modal open/> stay hidden when <Modal open>hi</Modal> works?",
                       "Is <Row gap={1}/> the same as <Row gap={1}>x</Row>?",
                       "Is <Button icon={<Plus />} /> the same as <Button>Save</Button>?",
                       '<document title="How to use <b> in HTML">\nUse <b>bold</b> sparingly.\n</document>',
                       '<item\n  id="1"\n  name="a"/>\n<item id="2">b</item>', '<a\n  href="x"\n  >text</a\n>',
                       "<note>\nquoted\n</note trailing words>", "<note>\nquoted\n<br> </note trailing words>"):
            with self.subTest(markup=markup):
                self.assertTrue(direct_user_text(f"{markup}\n{later}", complete=True).endswith("\n" + later))
        for prose in ("Stop once a<b holds.\nteam: off", "stop when count <limit holds\nteam: off"):
            with self.subTest(prose=prose):
                self.assertEqual(direct_user_text(prose), prose)
                self.assertEqual(direct_user_text(f"{prose}\nThen show it in <b>bold</b>.\ncontext: personal", complete=True),
                                 f"{prose}\n\ncontext: personal")
        listed = "- count <limit\n- price > 10\nUse <limit>100</limit>.\nteam: off"
        self.assertEqual(direct_user_text(listed, complete=True), "- count <limit\n- price > 10\n\nteam: off")
        fenced = "if a <b\n```\nfoo(c>d)\n```\nUse <b>bold</b>.\nteam: off"
        self.assertEqual(direct_user_text(fenced, complete=True), "if a <b\n\n\n\nteam: off")
        fraction = "<\u00bd>\nteam: off\n</\u00bd>"
        self.assertEqual(direct_user_text(fraction, complete=True), fraction)
        split = "is a <b bigger than c\nand x>y?\nteam: off"
        self.assertEqual(direct_user_text(split, complete=True), split)
        self.assertEqual(direct_user_text(split), "\n\n")
        self.assertEqual(direct_user_text("<br\nteam: off\n/>", complete=True), "\n\n")


if __name__ == "__main__":
    unittest.main()

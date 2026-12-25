"""Which texts hold a passage of the notes, and that the index follows every change of them."""

import os
import re
import sqlite3
import time
import unittest
from pathlib import Path

from context_store import Settings
from passages import INDEX, LARGEST, Passages
from test_support import PASSAGE, Sandbox


# About a booking page that no one has.
LANGUAGES = {
    'Chinese': '团队决定在下个季度之前把旧的预订页面全部换掉，先从移动端开始，每周五检查一次进度，如果遇到付款失败的问题就立刻退回旧版本，并且通知所有相关的同事。',
    'Japanese': '来月の第二週までに新しい予約画面を公開し、古い画面は月末に閉じる予定です。問題が見つかった場合は担当者がすぐに元の画面へ戻し、その日のうちに全員へ知らせます。',
    'Korean': '다음 달 둘째 주까지 새 예약 화면을 공개하고 이전 화면은 월말에 닫을 예정입니다. 문제가 발견되면 담당자가 바로 이전 화면으로 되돌리고 그날 안에 모두에게 알립니다. 지원 팀은 매주 금요일에 남은 문의를 함께 정리합니다.',
    'Thai': 'ทีมงานตัดสินใจว่าจะเปิดหน้าจองใหม่ภายในสัปดาห์ที่สองของเดือนหน้า และจะปิดหน้าเดิมในวันสิ้นเดือน หากพบปัญหาให้ผู้ดูแลย้อนกลับไปใช้หน้าเดิมทันที แล้วแจ้งทุกคนภายในวันเดียวกัน',
    'Hindi': 'टीम ने तय किया है कि नया बुकिंग पेज अगले महीने के दूसरे हफ्ते तक खुल जाएगा और पुराना पेज महीने के अंत में बंद कर दिया जाएगा। कोई समस्या मिलने पर जिम्मेदार व्यक्ति तुरंत पुराने पेज पर लौटेगा और उसी दिन सबको बताएगा।',
    'Russian': 'Команда решила открыть новую страницу бронирования до второй недели следующего месяца, а старую закрыть в конце месяца. Если найдётся ошибка, дежурный сразу вернёт прежнюю страницу и в тот же день сообщит об этом всем остальным.'}


def made_up(prefix: str, count: int = 40) -> str:
    return ' '.join(f'{prefix}{number:03d}' for number in range(count))


class PassageTests(Sandbox):
    def notes_in(self, text: str, until: float = 60) -> set[str]:
        index = Passages(Settings(self.settings_path))
        self.finished = index.update(time.monotonic() + until)
        return set(index.found(text).values())

    def test_any_27_words_of_a_note_are_found_and_23_are_not(self) -> None:
        words = made_up('record', 90).split()
        self.write(self.notes / 'context.md', ' '.join(words))
        for start in range(len(words) - 27 + 1):
            self.assertEqual(self.notes_in(' '.join(words[start:start + 27])), {'workspaces/my-app/context.md'}, start)
        self.assertEqual(self.notes_in(' '.join(words[:23])), set())
        self.assertEqual(self.notes_in(' '.join(words[::2])), set())

    def test_many_short_words_are_no_passage(self) -> None:
        self.write(self.notes / 'context.md', 'it is a an of to in on at by ' * 5)
        self.assertEqual(self.notes_in('it is a an of to in on at by ' * 5), set())

    def test_marks_breaks_and_letter_case_hide_nothing(self) -> None:
        words = PASSAGE.split()
        self.write(self.notes / 'context.md', PASSAGE)
        for text in (PASSAGE.upper(), '\n> '.join(words), '_'.join(words), '**' + '**, **'.join(words) + '**', ' \u0307 '.join(words), '\u200b'.join(words), 'Résumé: ' + PASSAGE + ' 数据',
                     'public ' * 50_000 + PASSAGE):
            with self.subTest(text=text[:40]):
                self.assertEqual(self.notes_in(text), {'workspaces/my-app/context.md'})

    def test_every_alphabet_is_read(self) -> None:
        for name, letters in (('digits', '0123456789'), ('Greek', 'αβγδεζηθικ'), ('Hebrew', 'אבגדהוזחטי'), ('Han', '一二三四五六七八九十'), ('German', 'ßäöüÄÖÜabc')):
            text = ' '.join(f'{number:06d}'.translate(str.maketrans('0123456789', letters)) for number in range(200, 240))
            with self.subTest(letters=name):
                self.write(self.notes / 'context.md', text)
                self.assertTrue(self.notes_in(text))

    def test_a_sentence_in_every_language_is_a_passage(self) -> None:
        for name, text in LANGUAGES.items():
            self.write(self.notes / 'context.md', f'# Notes\n\n- One.\n- {text}\n')
            for part in (text, f'See: {text[4:]}', f'<p>{text[:-3]}</p>', ' \n'.join(re.split(' ', text))):
                with self.subTest(language=name, part=part[:20]):
                    self.assertEqual(self.notes_in(part), {'workspaces/my-app/context.md'})
            with self.subTest(language=name):
                self.assertEqual(self.notes_in(text[:30]), set())

    def test_a_list_of_a_note_is_known_as_html(self) -> None:
        items = [made_up(f'item{number}x', 9) for number in range(5)]
        self.write(self.notes / 'context.md', ''.join(f'- {item} & it\'s <https://example.invalid/x>\n' for item in items))
        text = '<ul class="notes">' + ''.join(f'<li><b>{item}</b> &amp; it&#39;s https://example.invalid/x</li>\n' for item in items) + '</ul>'
        self.assertEqual(self.notes_in(text), {'workspaces/my-app/context.md'})

    def test_every_kind_of_private_text_is_known(self) -> None:
        elsewhere = self.home / 'elsewhere'
        self.configure({'slug': 'other', 'roots': ['/x'], 'context_dir': str(elsewhere / 'notes')},
                       project={'context_sources': [str(elsewhere / 'source.txt')], 'topic_sources': [str(elsewhere / 'topic.md')], 'topic_dirs': [str(elsewhere / 'topics')],
                                'privacy_roots': [str(elsewhere / 'private')]})
        files = {self.notes / 'context.md': 'workspaces/my-app/context.md', self.notes / 'projects/one/deep.md': 'workspaces/my-app/projects/one/deep.md', self.context / 'inbox.md': 'inbox.md',
                 self.context / 'local/personal.md': 'local/personal.md', **{elsewhere / name: str(elsewhere / name) for name in
                 ('notes/projects/plan.md', 'source.txt', 'topic.md', 'topics/one.md', 'private/data.csv', 'private/deep/code.py')}}
        for number, file in enumerate(files):
            self.write(file, made_up(f'text{number}x'))
        self.store.save('my-app', 'long', made_up('saved'), 'x', 'prompt-1')
        for number, name in enumerate(files.values()):
            with self.subTest(name=name):
                self.assertEqual(self.notes_in(made_up(f'text{number}x')), {name})
        self.assertEqual(self.notes_in(made_up('saved')), {'your saved lines'})

    def test_other_files_are_no_notes(self) -> None:
        for name in ('workspaces/my-app/image.png', 'workspaces/my-app/.git/hidden.md', 'local/runs/run-1/task.md', 'workspaces/my-app/local/refresh/staged.md'):
            self.write(self.context / name, PASSAGE)
        self.assertEqual(self.notes_in(PASSAGE), set())

    def test_the_index_follows_every_change(self) -> None:
        note = self.write(self.notes / 'context.md', PASSAGE)
        self.assertTrue(self.notes_in(PASSAGE))
        self.write(note, made_up('changed'))
        self.assertEqual((self.notes_in(PASSAGE), self.notes_in(made_up('changed'))), (set(), {'workspaces/my-app/context.md'}))
        note.rename(self.notes / 'brief.md')
        self.assertEqual(self.notes_in(made_up('changed')), {'workspaces/my-app/brief.md'})
        (self.notes / 'brief.md').unlink()
        self.assertEqual(self.notes_in(made_up('changed')), set())
        self.store.save('my-app', 'long', PASSAGE, 'x', 'prompt-1')
        self.assertEqual(self.notes_in(PASSAGE), {'your saved lines'})
        self.store.forget('my-app', 'long')
        self.assertEqual(self.notes_in(PASSAGE), set())

    def test_a_note_that_did_not_change_is_not_read_again(self) -> None:
        note = self.write(self.notes / 'context.md', PASSAGE)
        self.notes_in(PASSAGE)
        state = note.stat()
        self.write(note, made_up('changed', 40)[:len(PASSAGE)])
        os.utime(note, ns=(state.st_atime_ns, state.st_mtime_ns))
        self.assertTrue(self.notes_in(PASSAGE))

    def test_two_notes_with_one_text_are_both_known(self) -> None:
        first = self.write(self.notes / 'context.md', PASSAGE)
        self.write(self.notes / 'brief.md', PASSAGE)
        self.notes_in(PASSAGE)
        first.unlink()
        self.assertEqual(self.notes_in(PASSAGE), {'workspaces/my-app/brief.md'})

    def test_what_cannot_be_read_as_text_is_left_out(self) -> None:
        self.configure(project={'privacy_roots': [str(self.home / 'private')]})
        (self.home / 'private').mkdir()
        (self.home / 'private/data.bin').write_bytes(b'\0' + PASSAGE.encode())
        with (self.home / 'private/large.log').open('w') as file:
            file.write(PASSAGE)
            file.truncate(LARGEST + 1)
        (self.home / 'private/gone.md').symlink_to(self.home / 'missing.md')
        self.write(self.notes / 'context.md', made_up('other'))
        self.assertEqual(self.notes_in(PASSAGE), set())
        self.assertTrue(self.notes_in(made_up('other')))

    def test_reading_goes_on_with_the_next_call(self) -> None:
        for number in range(5):
            self.write(self.notes / f'projects/note-{number}.md', made_up(f'note{number}x'))
        self.notes_in('', until=-1)
        self.assertFalse(self.finished)
        self.assertEqual(self.notes_in(made_up('note4x')), {'workspaces/my-app/projects/note-4.md'})
        self.assertTrue(self.finished)

    def test_calls_that_read_the_notes_at_once_agree(self) -> None:
        # Each of these saw the note before the other had read it.
        self.write(self.notes / 'context.md', PASSAGE)
        settings = Settings(self.settings_path)
        first, second = Passages(settings), Passages(settings)
        wait = second.connection.execute
        for index in (first, second):
            index.connection.execute('SELECT count(*) FROM note').fetchone()
        self.assertTrue(first.update(time.monotonic() + 60))
        self.assertTrue(second.update(time.monotonic() + 60))
        self.assertTrue(first.found(PASSAGE))
        self.assertEqual(wait('SELECT count(*) FROM note WHERE path LIKE "%context.md"').fetchone()[0], 1)
        self.assertEqual(wait('SELECT count(*) FROM passage WHERE note NOT IN (SELECT id FROM note)').fetchone()[0], 0)

    def test_an_index_of_another_release_is_made_anew(self) -> None:
        self.write(self.notes / 'context.md', PASSAGE)
        self.notes_in(PASSAGE)
        file = self.settings_path.with_name(INDEX)
        with sqlite3.connect(file) as connection:
            connection.executescript('DROP TABLE passage; CREATE TABLE passage (other TEXT); PRAGMA user_version=99')
        connection.close()
        self.assertTrue(self.notes_in(PASSAGE))
        # It holds numbers and names, and no text of a note.
        self.assertNotIn(b'madeup001', file.read_bytes())


class WhereTests(Sandbox):
    def test_the_index_lies_beside_its_settings_file(self) -> None:
        Passages(Settings(self.settings_path))
        self.assertTrue(Path(self.settings_path.parent, INDEX).is_file())


if __name__ == '__main__':
    unittest.main()

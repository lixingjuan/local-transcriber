import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication

from desktop_notes import NotesPreview
from desktop_vocabulary import WordDetail
from desktop_word_notes import MODEL, WordNoteDialog, example_format, example_markdown
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore
from word_detail_web import detail_document


class WordNoteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = VocabularyStore(self.root / "words.sqlite")
        self.context = VocabularyContext(self.store)

    def test_shared_note_draft_uses_sentence_and_saves_under_headword(self):
        sentence = "RFID stands for Radio Frequency Identification."
        detail = WordDetail(self.context)
        study = WordDetail(self.context)
        self.addCleanup(detail.close)
        self.addCleanup(study.close)
        detail.show_request(WordDetailRequest("stands for", sentence=sentence))
        study.show_request(WordDetailRequest("stand for"))

        detail.body.action_requested.emit("edit-note", "")
        editor = detail.findChild(WordNoteDialog)
        self.assertIsNotNone(editor)
        self.addCleanup(editor.close)
        self.assertEqual(editor.sentence.text(), sentence)
        replies = [
            self.reply({"models": [{"name": MODEL, "size": 1900000000}]}),
            self.reply({"message": {"content": json.dumps({
                "headword": "stand for",
                "source_translation": "RFID 是射频识别的缩写。",
                "example_1": {"english": "原文：The dove stands for peace.", "chinese": "翻译：鸽子象征和平。"},
                "example_2": {"english": "We stand for equal rights.", "chinese": "我们支持人人享有平等权利。"},
            })}}),
        ]
        with patch.object(editor, "_request", side_effect=replies) as request:
            editor.generate.click()
            editor._models_ready()
            self.assertEqual(request.call_args.args[0], "/api/chat")
            payload = request.call_args.args[1]
            self.assertEqual(json.loads(payload["messages"][1]["content"]), {
                "查询词": "stands for", "原句": sentence,
            })
            self.assertEqual(payload["format"]["required"], [
                "headword", "source_translation", "example_1", "example_2",
            ])
            editor._draft_ready()

        self.assertIsNone(self.store.word_note("stands for"))
        self.assertEqual(editor.headword.text(), "stand for")
        self.assertEqual(editor.editor.toPlainText(), (
            f"{sentence}  \nRFID 是射频识别的缩写。\n\n"
            "The dove stands for peace.  \n鸽子象征和平。\n\n"
            "We stand for equal rights.  \n我们支持人人享有平等权利。"
        ))
        editor.editor.appendPlainText("\n**不要和 stand in for 混淆。**")
        expected = ("stand for", editor.editor.toPlainText().strip())
        editor.save_button.click()

        self.assertEqual(self.store.word_note("STANDS_for"), expected)
        self.assertEqual(detail.current_note, expected)
        self.assertEqual(study.current_note, expected)
        self.assertEqual(VocabularyStore(self.store.path).word_note("stand for"), expected)

    def test_missing_model_leaves_editor_available(self):
        editor = WordNoteDialog(self.context, WordDetailRequest("stand for"), None, None)
        self.addCleanup(editor.close)
        with patch.object(editor, "_request", return_value=self.reply({"models": []})) as request:
            editor.generate.click()
            editor._models_ready()

        request.assert_called_once_with("/api/tags")
        self.assertIn(f"ollama pull {MODEL}", editor.status.text())
        editor.editor.setPlainText("**支持、倡导**")
        editor.save_button.click()
        self.assertEqual(self.store.word_note("stand for"), ("stand for", "**支持、倡导**"))

    def test_can_link_a_form_to_an_existing_note_without_copying_it(self):
        self.store.save_word_note("stand for", "stand for", "## 表示", None, None)
        editor = WordNoteDialog(self.context, WordDetailRequest("stood for"), None, None)
        self.addCleanup(editor.close)
        editor.headword.setText("stand for")
        editor.save_button.click()
        self.assertEqual(self.store.word_note("stood for"), ("stand for", "## 表示"))

    def test_no_source_requires_three_distinct_examples(self):
        self.assertNotIn("source_translation", example_format(False)["required"])
        pairs = [
            {"english": "He reads every night.", "chinese": "他每天晚上都读书。"},
            {"english": "Can you read this sign?", "chinese": "你能读懂这个标志吗？"},
            {"english": "I read the news on my phone.", "chinese": "我用手机看新闻。"},
        ]
        draft = {f"example_{index}": pair for index, pair in enumerate(pairs, 1)}
        markdown = example_markdown(draft, "")
        self.assertEqual(markdown.count("\n\n"), 2)
        self.assertIn("news on my phone.  \n我用手机看新闻。", markdown)
        with self.assertRaises(ValueError):
            example_markdown({**draft, "example_2": pairs[0]}, "")
        with self.assertRaises(ValueError):
            example_markdown({**draft, "example_2": {**pairs[1], "chinese": pairs[1]["english"]}}, "")

    def test_incomplete_reply_retries_once_without_erasing_manual_draft(self):
        editor = WordNoteDialog(self.context, WordDetailRequest("stand for"), None, None)
        self.addCleanup(editor.close)
        editor.editor.setPlainText("手写内容")
        incomplete = {"message": {"content": '{"headword":"stand for"}'}}
        replies = [
            self.reply({"models": [{"name": MODEL, "size": 1900000000}]}),
            self.reply(incomplete), self.reply(incomplete),
        ]
        with patch.object(editor, "_request", side_effect=replies) as request, patch.object(
            editor, "_confirm", return_value=True,
        ):
            editor.generate.click()
            editor._models_ready()
            editor._draft_ready()
            self.assertFalse(editor.generate.isEnabled())
            self.assertIn("请重新生成", json.loads(request.call_args.args[1]["messages"][1]["content"]))
            editor._draft_ready()
        self.assertEqual(request.call_count, 3)
        self.assertTrue(editor.generate.isEnabled())
        self.assertEqual(editor.editor.toPlainText(), "手写内容")

    def test_markup_is_rendered_as_safe_markdown(self):
        page = detail_document([], [], "token", word="stands for", note=(
            "stand for", "## 是……的缩写\n\n> **RFID**\n\n<img src=x>\n\n![x](file:///tmp/x)",
        ))
        self.assertIn("<h2>是……的缩写</h2>", page)
        self.assertIn("<strong>RFID</strong>", page)
        self.assertIn("<blockquote>", page)
        self.assertNotIn("<img src=x>", page)
        self.assertNotIn('src="file:', page)

    def test_legacy_generated_note_displays_plain_pairs(self):
        markdown = (
            "### 无线电\n#### 无线电台\n- radio (n.)\n- 一种无线通信设备。\n"
            "- 原句：The radio station is located in the city center. (电台位于城市中心。)\n"
            "- 易混用法：television (电视)\n"
            "- 原句：We watch television instead of listening to the radio. (我们看电视而不是听收音机。)\n"
            "\n#### 收音机\n- 原句：I use my radio to listen to the news. (我用收音机收听新闻。)"
        )
        self.store.save_word_note("radio", "radio", markdown, None, None)
        note = self.store.word_note("radio")
        page = detail_document([], [], "token", word="radio", note=note)
        self.assertIn('The <span class="example-term">radio</span> station is located in the city center.<br', page)
        self.assertIn("我用收音机收听新闻。", page)
        self.assertNotIn("原句：", page)
        self.assertNotIn("易混用法", page)
        self.assertNotIn("无线电台", page)
        self.assertEqual(self.store.word_note("radio"), ("radio", markdown))

    def test_highlights_complete_words_only_in_english_examples(self):
        markdown = (
            "## Notes on radio\n\n"
            "Radio and **radio** use different casing; radioactivity is a different word.  \n"
            "Radio 和 radio 的大小写不同。\n\n"
            "A note about radio without a translation."
        )
        page = detail_document([], [], "token", word="radio", note=("radio", markdown))
        self.assertEqual(page.count('class="example-term"'), 2)
        self.assertIn('<span class="example-term">Radio</span>', page)
        self.assertIn('<strong><span class="example-term">radio</span></strong>', page)
        self.assertIn("radioactivity is a different word.", page)
        self.assertIn("Radio 和 radio 的大小写不同。", page)
        self.assertIn("<h2>Notes on radio</h2>", page)

    def test_highlights_current_phrase_and_its_saved_headword(self):
        markdown = (
            "RFID stands for Radio Frequency Identification.  \n"
            "RFID 是射频识别的缩写。\n\n"
            "We stand for equal rights.  \n"
            "我们支持人人享有平等权利。\n\n"
            "They stand **for** freedom.  \n"
            "他们支持自由。"
        )
        page = detail_document([], [], "token", word="stands for", note=("stand for", markdown))
        self.assertIn('<span class="example-term">stands for</span>', page)
        self.assertIn('<span class="example-term">stand for</span>', page)
        self.assertIn('<span class="example-term">stand </span><strong><span class="example-term">for</span></strong>', page)

    def test_reader_sentence_uses_the_selected_occurrence(self):
        preview = NotesPreview(self.root)
        self.addCleanup(preview.close)
        preview.setPlainText("😀 Ask what it stands for. RFID stands for Radio Frequency Identification. Read on.")
        first = preview.document().find("stands for")
        second = preview.document().find("stands for", first)
        preview.setTextCursor(second)
        self.assertEqual(preview.lookup_sentence("stands for"),
                         "RFID stands for Radio Frequency Identification.")

    @staticmethod
    def reply(payload):
        reply = Mock()
        reply.attribute.return_value = 200
        reply.error.return_value = QNetworkReply.NetworkError.NoError
        reply.readAll.return_value = json.dumps(payload).encode()
        return reply

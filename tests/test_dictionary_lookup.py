import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from desktop_dictionary import DictionaryLookupWorkspace
from dictionary_library import DictionaryLibraryEntry
from dictionary_search import DictionarySearchResults, DictionarySearchService, WordSearchResult
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import VocabularyStore
from word_detail_web import definition_html, detail_document


class DictionaryLookupWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.store = VocabularyStore(Path(self.temporary_directory.name) / "vocabulary.sqlite3")
        self.context = VocabularyContext(self.store)
        self.context.search = Mock()
        self.context.search.word_details.side_effect = self.store.global_details
        self.workspace = DictionaryLookupWorkspace(self.context)
        self.workspace.detail._next_accent = Mock()
        self.addCleanup(self.workspace.close)

    def test_lists_words_and_opens_shared_detail(self):
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("structure", ("导入词典",)),),
        )
        self.workspace.search.setText("str")

        self.workspace._search_now()

        self.assertEqual(self.workspace.results.count(), 2)
        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))
        self.workspace.detail._next_accent.assert_not_called()
        self.assertEqual(self.store.favorite_count(), 0)

        result = self.workspace.results.currentItem()
        self.workspace.results.itemClicked.emit(result)
        self.workspace.results.itemClicked.emit(result)

        self.assertEqual(self.workspace.detail._next_accent.call_count, 2)
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

    def test_search_timer_adds_only_the_exact_first_result_to_favorites(self):
        self.context.search.search.return_value = DictionarySearchResults(words=(
            WordSearchResult("structure", ("主要词库",)),
            WordSearchResult("structured", ("主要词库",)),
        ))
        changes = QSignalSpy(self.workspace.detail.favorite_changed)

        self.workspace.search.setText(" STRUCTURE ")

        self.assertTrue(changes.wait(2000))
        self.assertEqual(self.store.favorite_words_by_recency(), ["structure"])
        self.assertEqual(self.workspace.detail.favorite_button.text(), "★ 已加入")
        self.workspace.detail._next_accent.assert_not_called()

        self.workspace.search.returnPressed.emit()

        self.assertEqual(changes.count(), 1)
        self.assertEqual(self.store.favorite_count(), 1)
        self.workspace.search.clear()
        self.assertEqual(self.workspace.results.item(0).text(), "structure")

    def test_empty_query_shows_recent_favorites_without_autoplay(self):
        self.store.set_favorite("atmosphere", True)
        self.store.set_favorite("structure", True)
        self.workspace.ensure_loaded()

        self.assertTrue(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.results.accessibleName(), "生词本")
        self.assertEqual(self.workspace.results.item(0).text(), "structure")
        self.assertEqual(self.workspace.results.item(1).text(), "atmosphere")
        self.assertIsNone(self.workspace.results.currentItem())
        self.assertEqual(self.workspace.detail.current_word, "")
        self.context.search.search.assert_not_called()

        self.workspace.results.setCurrentRow(0)

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="structure"))
        self.workspace.detail._next_accent.assert_not_called()

        self.workspace.results.itemClicked.emit(self.workspace.results.currentItem())

        self.workspace.detail._next_accent.assert_called_once()
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

        self.workspace.detail.favorite_button.click()

        self.assertEqual(self.workspace.results.count(), 1)
        self.assertEqual(self.workspace.results.item(0).text(), "atmosphere")
        self.assertEqual(self.workspace.detail.current_word, "structure")
        self.workspace.detail._next_accent.assert_called_once()

    def test_clearing_search_shows_new_favorite(self):
        self.workspace.ensure_loaded()
        self.assertFalse(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.status.text(), "生词本暂无单词")
        self.store.set_favorite("structure", True)
        self.workspace.ensure_loaded()
        self.context.search.search.return_value = DictionarySearchResults(
            words=(WordSearchResult("atmosphere", ("主要词库",)),),
        )

        self.workspace.search.setText("atm")
        self.assertEqual(self.workspace.results.count(), 0)
        self.assertFalse(self.workspace.status.isHidden())
        self.workspace.search.returnPressed.emit()
        self.workspace.detail.favorite_button.click()

        self.assertEqual(self.workspace.search.text(), "atm")
        self.assertEqual(self.workspace.detail.current_word, "atmosphere")
        self.assertEqual(self.workspace.results.item(0).text(), "单词")
        self.assertEqual(self.workspace.results.item(1).text(), "atmosphere")

        self.workspace.search.clear()

        self.assertTrue(self.workspace.status.isHidden())
        self.assertEqual(self.workspace.results.item(0).text(), "atmosphere")
        self.assertEqual(self.workspace.results.item(1).text(), "structure")
        self.assertEqual(self.workspace.detail.current_word, "")

    def test_return_can_directly_query_an_unindexed_word(self):
        self.context.search.search.return_value = DictionarySearchResults(())
        self.workspace.search.setText("unindexed")

        self.workspace._open_from_keyboard()

        self.assertEqual(self.workspace.detail.current_request, WordDetailRequest(word="unindexed", autoplay=True))
        self.workspace.detail._next_accent.assert_called_once()
        self.assertEqual(self.workspace.detail.pending_accents, ["英音", "美音"])

    def test_typing_debounces_search_but_return_searches_immediately(self):
        self.context.search.search.return_value = DictionarySearchResults(())

        self.workspace.search.setText("str")

        self.assertTrue(self.workspace.search_timer.isActive())
        self.context.search.search.assert_not_called()

        self.workspace.search.returnPressed.emit()

        self.assertFalse(self.workspace.search_timer.isActive())
        self.context.search.search.assert_called_once_with("str")

    def test_global_detail_displays_primary_definition(self):
        self.context.search.word_details.side_effect = None
        self.context.search.word_details.return_value = (
            [("主要词库", "ˈstrʌktʃə", "结构；构造")], [],
        )

        self.workspace.detail.show_request(WordDetailRequest(word="structure"))

        self.assertIn("主要词库", self.workspace.detail.meaning.text())
        self.assertIn("结构；构造", self.workspace.detail.meaning.text())
        markup = detail_document(self.workspace.detail.definition_entries, [], "test")
        self.assertNotIn("<h2>释义</h2>", markup)
        self.assertNotIn("主要词库", markup)
        self.assertNotIn("ECDICT", markup)
        self.assertIn("<p>结构；构造</p>", markup)

    def test_dictionary_phonetic_follows_accent_buttons_when_an_accent_has_no_ipa(self):
        self.context.search.word_details.side_effect = None
        self.context.search.word_details.return_value = ([
            ("主要词库", "təˈmɑː.təʊ", "释义"),
            ("主要词库", "/təˈmeɪ.toʊ/", "释义"),
        ], [])
        pronunciations = [
            (("file:///uk.ogg", "uk.ogg", "英音", ""), "/təˈmɑː.təʊ/"),
            (("file:///us.ogg", "us.ogg", "美音", ""), "/təˈmeɪ.toʊ/"),
        ]
        detail = self.workspace.detail
        pronunciation_row = detail.detail_layout.itemAt(1).layout()
        self.assertEqual(pronunciation_row.indexOf(detail.phonetic), 2)
        for count in range(3):
            with self.subTest(accent_count=count), patch(
                "desktop_vocabulary.wiktionary_pronunciations", return_value=pronunciations[:count],
            ):
                detail.show_request(WordDetailRequest(word="tomato"))
                self.assertEqual(detail.phonetic.isHidden(), count == 2)
                self.assertEqual(detail.phonetic.text(), "/təˈmɑː.təʊ/   /təˈmeɪ.toʊ/")
                for (_, _, accent, _), ipa in pronunciations[:count]:
                    self.assertIn(ipa, detail.accent_buttons[accent].text())

    def test_extra_recordings_play_from_the_more_pronunciations_menu(self):
        self.context.search.word_details.side_effect = None
        self.context.search.word_details.return_value = ([], [])
        primary = ("file:///us.ogg", "us.ogg", "美音", "Wiktionary")
        another_us = ("file:///us-alt.ogg", "us-alt.ogg", "美音", "另一条美音")
        unclassified = ("file:///other.ogg", "other.ogg", "真人", "未标注口音")
        detail = self.workspace.detail
        with patch("desktop_vocabulary.local_recordings", return_value=[]), patch(
            "desktop_vocabulary.wiktionary_pronunciations",
            side_effect=[[(recording, "/ˈpɹaɪmeɪt/") for recording in (primary, another_us, unclassified)],
                         [(primary, "/ˈpɹaɪmeɪt/")]],
        ), patch("desktop_vocabulary.QMediaPlayer") as player:
            detail.show_request(WordDetailRequest(word="primate"))

            self.assertFalse(detail.more_pronunciations.isHidden())
            actions = detail.pronunciation_menu.actions()
            self.assertEqual(
                [action.text() for action in actions], ["美音 · 另一条美音", "真人 · 未标注口音"],
            )
            self.assertEqual(detail.accent_indices, {"美音": 0})

            actions[0].trigger()
            player.return_value.play.assert_called_once()
            url, = player.return_value.setSource.call_args.args
            self.assertEqual(url.toString(), another_us[0])

            actions[1].trigger()
            url, = player.return_value.setSource.call_args.args
            self.assertEqual(url.toString(), unclassified[0])

            detail.show_request(WordDetailRequest(word="tomato"))
            self.assertTrue(detail.more_pronunciations.isHidden())
            self.assertTrue(detail.pronunciation_menu.isEmpty())

    def test_inflected_word_displays_its_types_and_lemma_forms(self):
        library = Mock()
        library.title = "主要词库"
        entries = {
            "learnt": "1:dp/0:learn/p:learnt",
            "learn": "d:learned/i:learning/p:learned/3:learns/0:learn/1:d",
            "fresco": "s:frescoes/f:frescos/f:frescoes",
        }
        library.lookup.side_effect = lambda word: [DictionaryLibraryEntry(
            word, "", "", "释义", "", None, None, "", None, None, entries[word], "", "",
        )]
        self.context.search = DictionarySearchService(self.store, primary_library=library)

        self.workspace.detail.show_request(WordDetailRequest(word="learnt"))

        markup = definition_html(self.workspace.detail.definition_entries, word="learnt")
        self.assertIn("当前词形 过去分词、过去式", markup)
        self.assertIn("过去式 learnt", markup)
        self.assertIn('data-value="learn" aria-label="查询原形 learn">learn</button>', markup)
        self.assertEqual(markup.count('data-action="lemma"'), 1)
        self.assertIn("第三人称单数 learns", markup)
        self.assertIn("现在分词 learning", markup)
        self.assertEqual(markup.count("当前词形"), 1)
        self.assertNotIn("词形变化", markup)
        self.assertLess(markup.index("现在分词 learning"), markup.index("<p>释义</p>"))

        self.workspace.detail.show_request(WordDetailRequest(word="learn"))
        markup = definition_html(self.workspace.detail.definition_entries, word="learn")
        self.assertNotIn('data-action="lemma"', markup)

        self.workspace.detail.show_request(WordDetailRequest(word="fresco"))

        markup = definition_html(self.workspace.detail.definition_entries, word="fresco")
        self.assertIn("复数 frescos", markup)
        self.assertNotIn('data-action="lemma"', markup)
        self.assertEqual(markup.count("复数 frescoes"), 1)
        self.assertLess(markup.index("复数 frescoes"), markup.index("<p>释义</p>"))


if __name__ == "__main__":
    unittest.main()

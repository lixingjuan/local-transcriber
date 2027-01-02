import json
import os
import sys
import tempfile
import unittest
import wave
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import sleep
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QSettings, QThreadPool, Qt, QUrl, QVariantAnimation
from PySide6.QtGui import QImage, QTextTable, QWheelEvent
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFrame, QLabel, QLineEdit, QMenu,
    QMessageBox, QPushButton, QStyle, QStyleOptionComboBox, QTreeWidgetItem, QWidget,
)

from bbc_learning import REAL_EASY_ENGLISH, Episode
from desktop_app import (
    APP_DISPLAY_NAME,
    BbcBatch,
    BbcCatalogDialog,
    DESKTOP_LANGUAGE,
    ElidedLabel,
    HistoryLibrary,
    HistoryRowDelegate,
    INTERNAL_APP_NAME,
    LinkImportDialog,
    MainWindow,
    Retranscription,
    TranscriptionWorker,
    replace_transcript_files,
)
from desktop_notes import NotesPreview, NotesWorkspace, _quote_frames
from desktop_tree import (
    SIDEBAR_HANDLE_WIDTH, SIDEBAR_LAYOUT_MARGINS, TREE_ANIMATION_MS, SidebarSplitter,
)
from desktop_vocabulary import WordDetailDialog
from desktop_word_notes import WordNoteDialog
from history_store import HistoryStore
from listening_status import StatusEntry, synchronize as synchronize_learning_status
from mac_translation import TranslationCache
from transcribe import SpeakerSpan, TranscriptSegment, TranscriptWord
from vocabulary_context import WordDetailRequest


class DesktopAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        cloud_directory = self.enterContext(tempfile.TemporaryDirectory())
        self.cloud_root = Path(cloud_directory).resolve() / "iCloud" / "声迹"
        self.cloud_recordings = self.cloud_root / "转写资料"
        self.enterContext(patch("desktop_app.CLOUD_ROOT", self.cloud_root))
        self.enterContext(patch("desktop_app.CLOUD_RECORDINGS_DIR", self.cloud_recordings))
        settings = QSettings("LocalTranscriber", "LocalTranscriber")
        settings.remove("selectedWorkspace")
        settings.remove("windowGeometry")

    def close_cloud_reader(self, window):
        window.close()
        QThreadPool.globalInstance().waitForDone(5_000)
        window.media_player.setSource(QUrl())
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)

    def test_dialog_buttons_keep_the_same_height_when_default_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
            note = WordNoteDialog(window.vocabulary_context, WordDetailRequest("perception"), None, window)
            message = QMessageBox(window)
            message.setText("是否继续？")
            message.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
            try:
                for dialog in (note, message):
                    with self.subTest(dialog=type(dialog).__name__):
                        dialog.show()
                        buttons = dialog.findChild(QDialogButtonBox).buttons()
                        self.assertGreater(len(buttons), 1)
                        for default in buttons:
                            default.setDefault(True)
                            self.app.processEvents()
                            self.assertTrue(default.isDefault())
                            self.assertEqual(len({button.height() for button in buttons}), 1)
                            self.assertEqual(len({button.sizeHint().height() for button in buttons}), 1)
                            self.assertEqual(len({button.geometry().top() for button in buttons}), 1)
            finally:
                note.close()
                message.close()
                window.close()

    def test_sidebar_layout_uses_inset_content_and_centered_divider(self):
        self.assertEqual(SIDEBAR_LAYOUT_MARGINS, (12, 12, 12, 8))
        splitter = SidebarSplitter(Qt.Orientation.Horizontal)
        self.addCleanup(splitter.close)
        splitter.addWidget(QWidget())
        splitter.addWidget(QWidget())
        splitter.resize(600, 400)
        splitter.setSizes([240, 360])
        splitter.show()
        self.app.processEvents()

        handle = splitter.handle(1)
        self.assertEqual(
            splitter.widget(1).geometry().left() - splitter.widget(0).geometry().right() - 1,
            SIDEBAR_HANDLE_WIDTH,
        )
        self.assertEqual(
            splitter.divider_position(), handle.geometry().x() + handle.width() // 2,
        )

    def test_restores_selected_workspace_and_window_geometry(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = str(Path(directory) / "settings.ini")
            settings = QSettings(settings_path, QSettings.Format.IniFormat)
            first = MainWindow(settings=settings)
            first.setGeometry(1, 91, 900, 680)
            vocabulary = next(
                button
                for button in first._workspace_buttons.buttons()
                if button.property("workspace") == "vocabulary"
            )
            vocabulary.click()
            first.close()

            restored = MainWindow(
                settings=QSettings(settings_path, QSettings.Format.IniFormat)
            )
            self.addCleanup(restored.close)

            self.assertIs(restored._workspace_stack.currentWidget(), restored.vocabulary_workspace)
            self.assertEqual(restored.geometry(), first.geometry())

    def test_dictionary_is_a_top_level_workspace_and_restores_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = str(Path(directory) / "settings.ini")
            first = MainWindow(settings=QSettings(settings_path, QSettings.Format.IniFormat))
            dictionary = next(
                button for button in first._workspace_buttons.buttons()
                if button.property("workspace") == "dictionary"
            )

            dictionary.click()
            first.close()

            restored = MainWindow(
                settings=QSettings(settings_path, QSettings.Format.IniFormat)
            )
            self.addCleanup(restored.close)
            self.assertIs(restored._workspace_stack.currentWidget(), restored.dictionary_workspace)
            self.assertEqual(dictionary.text(), "查词")

    def test_reader_lookup_reuses_the_floating_word_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
            self.addCleanup(window.close)
            store = window.vocabulary_context.store

            with patch("desktop_vocabulary.WordDetail.play_pronunciations", autospec=True) as play:
                sentence = "She went home."
                window._open_reader_word("went", QPoint(100, 100), sentence)
                dialog = window.reader_word_dialog
                self.assertIsNotNone(dialog)
                self.assertEqual(dialog.detail.current_word, "went")
                self.assertTrue(store.is_favorite("went"))
                dialog.detail.favorite_button.click()
                self.assertFalse(store.is_favorite("went"))
                play.assert_called_once_with(dialog.detail)
                play.reset_mock()

                position = dialog.pos()
                detail = dialog.detail
                detail.body._receive_action(detail.body.token + '[1,"lemma","go"]')
                self.assertIs(window.reader_word_dialog, dialog)
                self.assertIsNone(window.vocabulary_workspace.word_dialog)
                self.assertEqual(dialog.pos(), position)
                self.assertEqual(detail.current_word, "go")
                self.assertTrue(store.is_favorite("go"))
                play.assert_called_once_with(detail)
                play.reset_mock()
                self.assertEqual(detail.current_request.sentence, "")
                self.assertFalse(detail.back_button.isHidden())
                detail.back_button.click()
                self.assertEqual(detail.current_word, "went")
                self.assertFalse(store.is_favorite("went"))
                self.assertEqual(detail.current_request.sentence, sentence)
                self.assertTrue(detail.back_button.isHidden())
                play.assert_not_called()

                window._open_reader_word("book", QPoint(120, 120))
                self.assertIs(window.reader_word_dialog, dialog)
                self.assertEqual(dialog.detail.current_word, "book")
                play.assert_called_once_with(dialog.detail)

            window.close()
            self.assertFalse(dialog.isVisible())

    def test_transcript_lookup_preserves_the_first_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
            self.addCleanup(window.close)
            transcript = window.transcript_list
            word = "takeaway"
            items = [{"start": 42.5, "end": 45, "text": "Here is the takeaway."}]
            first = str(root / "first.json")
            second = str(root / "second.json")
            with patch.object(window, "_load_preview_audio"), patch("desktop_vocabulary.WordDetail.play_pronunciations"):
                for title, record in (("First episode", first), ("Second episode", second)):
                    window.reader_title.setText(title)
                    window._show_transcript_result(str(root / "audio.wav"), items, record_key=record)
                    start = transcript.item(0).text().index(word)
                    transcript.selection = {0: (start, start + len(word))}
                    transcript._lookup_selection()
            source = window.vocabulary_context.store.favorite_source(word)
            self.assertEqual(source, {
                "kind": "transcript", "title": "First episode", "path": first,
                "timestamp_ms": 42500, "sentence": "Here is the takeaway.",
            })
            self.assertEqual(window.reader_word_dialog.detail.current_favorite_source, source)

    def test_restores_maximized_window_state(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = str(Path(directory) / "settings.ini")
            first = MainWindow(
                settings=QSettings(settings_path, QSettings.Format.IniFormat)
            )
            first.showMaximized()
            self.app.processEvents()
            first.close()

            restored = MainWindow(
                settings=QSettings(settings_path, QSettings.Format.IniFormat)
            )
            self.addCleanup(restored.close)

            self.assertTrue(restored.isMaximized())

    def test_invalid_link_stays_in_dialog(self):
        dialog = LinkImportDialog()
        dialog.url_edit.setText("example.com/video")

        self.assertTrue(dialog.error_label.isVisibleTo(dialog))
        self.assertFalse(dialog.import_button.isEnabled())
        self.assertEqual(dialog.url_edit.text(), "example.com/video")

    def test_valid_link_enables_import(self):
        dialog = LinkImportDialog()
        dialog.url_edit.setText("https://example.com/video")

        self.assertFalse(dialog.error_label.isVisibleTo(dialog))
        self.assertTrue(dialog.import_button.isEnabled())

    def test_bbc_import_preserves_resources_in_cloud_and_reopens_same_record(self):
        url = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-260910"
        worksheet = "https://downloads.bbc.co.uk/learningenglish/example_worksheet.pdf"
        episode = Episode("260910", "Can apps teach you a language?", url, worksheet_url=worksheet)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "audio.mp3"
            source.write_bytes(b"sample audio")
            cloud = root / "cloud"
            output = root / "output"
            window = MainWindow()
            self.addCleanup(self.close_cloud_reader, window)
            window.history_store = HistoryStore(root / "history.json")
            window.output_edit.setText(str(output))
            window.set_source(url, bbc_episode=episode)
            self.assertEqual(window.start_button.text(), "加入听读")
            worker = TranscriptionWorker(url, "small", "en", output, False, None, bbc_episode=episode)
            worker.completed.connect(window._on_completed)
            with (
                patch("desktop_app.resolve_episode", return_value=episode),
                patch("desktop_app.download_episode_audio", return_value=source),
                patch("desktop_app.transcribe", return_value=(
                    [TranscriptSegment(0.0, 1.0, "Hello!")], [], {"source": str(source)},
                )),
                patch("desktop_app.CLOUD_ROOT", cloud),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", cloud / "转写资料"),
            ):
                worker.run()
                mobile = cloud / "转写资料" / episode.folder
                payload = json.loads((mobile / "transcript.json").read_text(encoding="utf-8"))
                self.assertEqual(payload["metadata"]["bbc_episode"]["worksheet_url"], worksheet)
                self.assertEqual(payload["metadata"]["source"], "audio.mp3")
                self.assertEqual(payload["segments"][0]["translation"], "")
                self.assertEqual((mobile / "audio.mp3").read_bytes(), source.read_bytes())
                category = mobile.parent / "学习" / "BBC"
                category.mkdir(parents=True)
                moved = mobile.rename(category / mobile.name)
                window._marks_foreground(Qt.ApplicationState.ApplicationActive)
                record, = window.history_store.list_records()
                self.assertEqual(window.library.cloud_folder(record.id), moved)
                rows = window.library.record_list
                self.assertEqual([rows.item(i).text().splitlines()[0] for i in range(rows.count())],
                                 ["学习", "BBC", episode.title])
                renamed = moved.rename(category / "英语学习软件")
                window._marks_foreground(Qt.ApplicationState.ApplicationActive)
                self.assertEqual(window.library.cloud_folder(record.id), renamed)
                self.assertEqual(rows.count(), 3)
                window._select_bbc_episode(url + "?from=share")
                self.assertFalse(mobile.exists())
                self.assertIs(window.page_stack.currentWidget(), window.reader_page)
                self.assertEqual(window.reader_title.fullText(), episode.title)
                worksheet_action = window.bbc_resource_actions["worksheet_url"]
                self.assertEqual(worksheet_action.data(), QUrl(worksheet))
                self.assertTrue(worksheet_action.isVisible())
                self.assertIn(worksheet_action, window.reader_title.menu().actions())
                self.assertFalse(window.bbc_resource_actions["video_url"].isVisible())
                self.assertEqual(len(window.history_store.list_records()), 1)

    def test_retranscriptions_run_in_queue_order_after_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            history = HistoryStore(root / "history.json")
            records = []
            sources = []
            for name in ("First", "Second", "Third"):
                media = root / f"{name}.wav"
                with wave.open(str(media), "wb") as audio:
                    audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\0" * 16000)
                result = root / f"{name}.json"
                result.write_text(json.dumps({
                    "metadata": {"source": str(media)},
                    "segments": [{"start": 0.0, "end": 1.0, "text": "Old"}],
                }), encoding="utf-8")
                records.append(history.upsert(title=name, result_path=result, media_path=media))
                sources.append(media)

            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(history, settings)
            first_started = Event()
            release_first = Event()

            def recognize(**kwargs):
                if kwargs["media_path"] == sources[0]:
                    first_started.set()
                    release_first.wait(5)
                    raise RuntimeError("Test failure")
                return (
                    [TranscriptSegment(0.0, 1.0, "New")],
                    [TranscriptWord(0.0, 1.0, "New")],
                    {"source": str(kwargs["media_path"])},
                )

            with (
                patch("desktop_app.transcribe", side_effect=recognize) as transcribe,
                patch("desktop_app.diarize", return_value=[SpeakerSpan(0.0, 1.0, "SPEAKER_00")]),
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as confirm,
            ):
                try:
                    window.library.retranscribe_requested.emit(records[0].id)
                    window.start_button.click()
                    self.assertTrue(first_started.wait(3))
                    for record in (records[0], records[1], records[1], records[2]):
                        window.library.retranscribe_requested.emit(record.id)
                    self.assertEqual(confirm.call_count, 2)
                    self.assertEqual(transcribe.call_count, 1)
                    self.assertEqual(window.task_button.text(), "转写任务  3")
                    self.assertIn("排队 2", window.task_button.toolTip())
                    self.assertEqual(
                        [window.task_queue.item(i).text() for i in range(window.task_queue.count())],
                        [records[1].title, records[2].title],
                    )
                finally:
                    release_first.set()
                    for _ in range(500):
                        if window.thread is None:
                            break
                        self.app.processEvents()
                        sleep(0.01)

                self.assertIsNone(window.thread)
                self.assertEqual([call.kwargs["media_path"] for call in transcribe.call_args_list], sources)
                self.assertEqual(window.task_button.text(), "转写任务")
                self.assertEqual(window.task_queue.count(), 0)
                self.assertIn("Test failure", window.log_edit.toPlainText())
                for record, expected in zip(records, ("Old", "New", "New")):
                    payload = json.loads(Path(record.result_path).read_text(encoding="utf-8"))
                    self.assertEqual(payload["segments"][0]["text"], expected)
            self.close_cloud_reader(window)

    def test_retranscription_overwrites_record_and_resets_state_even_with_identical_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "BBC-6ME-260910"
            folder.mkdir()
            media = folder / "audio.wav"
            with wave.open(str(media), "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(b"\0" * 16000)
            episode = {"id": "260910", "title": "Episode"}
            items = [{"start": 0.0, "end": 1.0, "text": "Hello"}]
            result = folder / "transcript.json"
            result.write_text(json.dumps({
                "metadata": {"source": str(media), "bbc_episode": episode},
                "segments": items,
            }), encoding="utf-8")
            cloud_root = root / "cloud"
            cloud = cloud_root / "转写资料" / folder.name
            cloud.mkdir(parents=True)
            mobile = cloud / "transcript.json"
            mobile.write_text(json.dumps({
                "metadata": {"source": media.name, "bbc_episode": episode},
                "segments": items,
            }), encoding="utf-8")
            cloud_audio = cloud / media.name
            cloud_audio.write_bytes(media.read_bytes())
            history = HistoryStore(root / "history.json")
            record = history.upsert(title="Episode", result_path=result, media_path=media)
            history.rename_title(record.id, "My episode")
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(history, settings)
            window.translation_cache = TranslationCache(root / "cache")
            window.translation_cache.write(window.translation_cache.path_for(items), {"0": "旧译文"})
            position_key = window._playback_position_setting(str(result))
            settings.setValue(position_key, 400)
            settings.setValue("transcriptMarks/" + sha256(str(result).encode()).hexdigest(), [{"old": True}])
            with (
                patch("desktop_app.CLOUD_ROOT", cloud_root),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", cloud.parent),
                patch("desktop_app.download_episode_audio") as download,
                patch("desktop_app.transcribe", return_value=(
                    [TranscriptSegment(0.0, 1.0, "Hello")],
                    [TranscriptWord(0.0, 1.0, "Hello")],
                    {"source": str(cloud_audio), "model": "small"},
                )) as transcribe,
                patch("desktop_app.diarize", return_value=[SpeakerSpan(0.0, 1.0, "SPEAKER_00")]),
            ):
                window.library.retranscribe_requested.emit(record.id)
                self.assertEqual(window.source_edit.text(), str(media))
                media.unlink()
                window.library.retranscribe_requested.emit(record.id)
                self.assertEqual(window.source_edit.text(), str(cloud_audio))
                self.assertTrue(window.dialogue_check.isChecked())
                self.assertEqual(window.start_button.text(), "重新转写")
                window.start_button.click()
                for _ in range(200):
                    if window.thread is None:
                        break
                    self.app.processEvents()
                    sleep(0.01)
                self.assertIsNone(window.thread, window.log_edit.toPlainText())
                download.assert_not_called()
                self.assertEqual(transcribe.call_args.kwargs["media_path"], cloud_audio)
            self.assertTrue((folder / "transcript.dialogue.json").is_file())
            records = history.list_records()
            self.assertEqual([(entry.id, entry.title) for entry in records], [(record.id, "My episode")])
            self.assertFalse(settings.contains(position_key))
            self.assertEqual(window._transcript_marks, [])
            self.assertNotIn("translation", window._preview_items[0])
            metadata = json.loads(result.read_text(encoding="utf-8"))["metadata"]
            cloud_metadata = json.loads(mobile.read_text(encoding="utf-8"))["metadata"]
            self.assertEqual(metadata["bbc_episode"], episode)
            self.assertEqual(cloud_metadata["transcript_revision"], metadata["transcript_revision"])
            self.close_cloud_reader(window)

    def test_failed_speaker_detection_keeps_existing_transcript_and_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            audio = folder / "audio.mp3"
            audio.touch()
            result = folder / "transcript.json"
            result.write_text("original", encoding="utf-8")
            export = folder / "transcript.txt"
            export.write_text("original export", encoding="utf-8")
            worker = TranscriptionWorker(
                str(audio), "small", "en", folder, True, None,
                retranscription=Retranscription("record", result, result, {}),
            )
            errors = []
            worker.failed.connect(errors.append)
            with (
                patch("desktop_app.transcribe", return_value=(
                    [TranscriptSegment(0.0, 1.0, "Hello")],
                    [TranscriptWord(0.0, 1.0, "Hello")], {},
                )),
                patch("desktop_app.diarize", side_effect=RuntimeError("Speaker detection failed")),
            ):
                worker.run()
            self.assertEqual(errors, ["Speaker detection failed"])
            self.assertEqual(result.read_text(encoding="utf-8"), "original")
            self.assertEqual(export.read_text(encoding="utf-8"), "original export")
            self.assertEqual(set(folder.iterdir()), {audio, result, export})

    def test_retranscription_rolls_back_exports_if_replacing_json_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            staging = folder / "generated"
            staging.mkdir()
            result = folder / "transcript.json"
            export = folder / "transcript.txt"
            dialogue = folder / "transcript.dialogue.txt"
            for old in (result, export, dialogue):
                old.write_text("old", encoding="utf-8")
            generated = [staging / result.name, staging / export.name]
            for path in generated:
                path.write_text("new", encoding="utf-8")
            replace = Path.replace

            def fail_on_json(source, target):
                if target == result:
                    raise PermissionError("Cannot replace transcript")
                return replace(source, target)

            with patch.object(Path, "replace", fail_on_json):
                with self.assertRaisesRegex(PermissionError, "Cannot replace transcript"):
                    replace_transcript_files(
                        Retranscription("record", result, result, {}), generated, folder / "audio.mp3", lambda: None,
                    )
            for old in (result, export, dialogue):
                self.assertEqual(old.read_text(encoding="utf-8"), "old")

    def test_bbc_catalog_keeps_multiple_selections_and_counts_only_new_episodes(self):
        episodes = [Episode(identity, identity, "") for identity in ("261126", "261119", "261112")]
        dialog = BbcCatalogDialog(None, lambda identity: identity == "261126")
        self.addCleanup(QCoreApplication.sendPostedEvents, dialog, QEvent.Type.DeferredDelete)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.list.clear)
        self.assertFalse(dialog.open_button.isEnabled())
        self.assertEqual(dialog.open_button.objectName(), "dialogPrimaryButton")
        self.assertTrue(dialog.open_button.isDefault())
        for button in (dialog.refresh_button, dialog.source_button):
            self.assertEqual(button.objectName(), "dialogSecondaryButton")
            self.assertFalse(button.autoDefault())
            self.assertEqual(button.minimumHeight(), dialog.open_button.minimumHeight())
        dialog.show_episodes(episodes)
        self.assertEqual(dialog.status.text(), "全部可用节目 · 共 3 期")
        self.assertEqual(dialog.open_button.text(), "打开听读")
        dialog.list.item(2).setSelected(True)
        dialog.list.item(1).setSelected(True)
        dialog.show_episodes(episodes)
        self.assertEqual(dialog.selected_episodes(), episodes)
        self.assertEqual(dialog.open_button.text(), "准备导入 2 期")

    def test_bbc_catalog_actions_have_matching_geometry_while_refreshing(self):
        window = MainWindow()
        dialog = BbcCatalogDialog(window, lambda _: False, REAL_EASY_ENGLISH)
        self.addCleanup(window.close)
        self.addCleanup(dialog.close)
        dialog.show()
        actions = (dialog.refresh_button, dialog.source_button, dialog.open_button)
        for refreshing in (False, True):
            dialog.refresh_button.setEnabled(not refreshing)
            self.app.processEvents()
            self.assertEqual(len({button.height() for button in actions}), 1)
            self.assertEqual(len({button.geometry().top() for button in actions}), 1)
        self.assertFalse(dialog.refresh_button.autoDefault())
        self.assertTrue(dialog.open_button.isDefault())

    def test_history_sorts_all_sources_together_using_episode_or_added_date(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            inserted = {}
            with patch("history_store._now", return_value="2026-11-25T10:00:00+00:00"):
                for folder, title in (
                    ("BBC-6ME-261126", "Gen Z"), ("BBC-REE-261127", "Tea"),
                    ("BBC-REE-261120", "Embarrassment"), ("interview", "Interview"),
                ):
                    inserted[title] = store.upsert(title=title, result_path=root / folder / "transcript.json",
                                                   media_path=root / folder / "audio.mp3")
            dialog = HistoryLibrary(store.list_records())
            self.addCleanup(dialog.close)
            rows = [dialog.record_list.item(i) for i in range(dialog.record_list.count())]
            self.assertEqual([row.text().splitlines()[0] for row in rows], [
                "Tea", "Gen Z", "Interview", "Embarrassment",
            ])
            self.assertEqual(dialog._current_record_id(), inserted["Tea"].id)
            self.assertTrue(rows[0].text().splitlines()[1].startswith("2026-11-27"))
            self.assertTrue(rows[3].text().splitlines()[1].startswith("2026-11-20"))
            dialog.record_list.setCurrentItem(rows[3])
            dialog.set_records(store.list_records())
            self.assertEqual(dialog._current_record_id(), inserted["Embarrassment"].id)

    def test_local_history_order_and_dates_stay_stable_when_reopened(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            media = root / "audio.mp3"
            media.touch()
            result_paths = [root / "old.json", root / "new.json"]
            for path in result_paths:
                path.write_text(json.dumps({
                    "metadata": {"source": str(media)},
                    "segments": [{"start": 0, "end": 1, "text": "Hello"}],
                }), encoding="utf-8")
            with patch("history_store._now", side_effect=["2026-11-28T10:00:00", "2026-12-02T10:00:00"]):
                older = store.upsert(title="Older", result_path=result_paths[0], media_path=media)
                newer = store.upsert(title="Newer", result_path=result_paths[1], media_path=media)
            window = MainWindow(store)
            self.addCleanup(window.close)

            def listed_records():
                titles_and_dates = []
                for index in range(window.library.record_list.count()):
                    item = window.library.record_list.item(index)
                    if not item.data(Qt.ItemDataRole.UserRole):
                        continue
                    title, details = item.text().splitlines()
                    titles_and_dates.append((title, details.split("  ·  ", 1)[0]))
                return titles_and_dates

            expected = [("Newer", "2026-12-02"), ("Older", "2026-11-28")]
            self.assertEqual(listed_records(), expected)
            with patch("history_store._now", return_value="2026-12-04T10:00:00"):
                window._open_history_record(older.id)
            self.assertEqual(store.list_records()[0].id, older.id)
            self.assertEqual(listed_records(), expected)

            moved = root / "moved.json"
            result_paths[0].rename(moved)
            window._open_history_record(newer.id)
            with (
                patch("history_store._now", return_value="2026-12-05T10:00:00"),
                patch("desktop_app.QFileDialog.getOpenFileName", return_value=(str(moved), "")),
            ):
                window._open_history_record(older.id)
            self.assertEqual(store.get(older.id).result_path, str(moved.resolve()))
            self.assertEqual(listed_records(), expected)

    def test_history_word_timing_badge_updates_when_result_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            media = root / "audio.mp3"
            media.touch()
            segment = {"start": 0, "end": 1, "text": "Hello"}
            word = {"start": 0, "end": 1, "offset": 0, "length": 5}
            old_result = root / "old.json"
            old_result.write_text(json.dumps({"segments": [segment]}), encoding="utf-8")
            timed_result = root / "timed.json"
            timed_result.write_text(json.dumps([dict(segment, words=[word])]), encoding="utf-8")
            invalid_result = root / "invalid.json"
            invalid_result.write_text(
                json.dumps([dict(segment, words=[dict(word, length=6)])]), encoding="utf-8",
            )
            for result in (old_result, timed_result, invalid_result, root / "missing.json"):
                store.upsert(title=result.stem, result_path=result, media_path=media)
            records = store.list_records()
            library = HistoryLibrary(records)
            self.addCleanup(library.close)

            def rows():
                return dict(library.record_list.item(i).text().splitlines()
                            for i in range(library.record_list.count()))

            self.assertIn("无词级", rows()["old"])
            self.assertIn("有词级", rows()["timed"])
            self.assertIn("无词级", rows()["invalid"])
            self.assertIn("词级未知", rows()["missing"])

            old_result.write_text(
                json.dumps({"segments": [dict(segment, words=[word])]}), encoding="utf-8",
            )
            library.set_records(records)
            self.assertIn("有词级", rows()["old"])

    def test_history_disclosure_is_independent_and_search_temporarily_expands_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            folders = {}
            for folder, title in (("BBC-6ME-261126", "Long episode"), ("BBC-REE-261120", "Tea"), ("local", "Interview")):
                record = store.upsert(title=title, result_path=root / folder / "transcript.json", media_path=root / "audio.mp3")
                if folder != "local":
                    label = "BBC" if title == "Long episode" else "Other"
                    folders[record.id] = self.cloud_recordings / label / folder
            library = HistoryLibrary([])
            library.set_records(store.list_records(), cloud_folders=folders)
            self.addCleanup(library.close)
            library.show()
            self.app.processEvents()
            saved = []
            opened = []
            library.collapsed_groups_changed.connect(saved.append)
            library.open_requested.connect(opened.append)

            def row(prefix):
                return next(library.record_list.item(i) for i in range(library.record_list.count())
                            if library.record_list.item(i).text().startswith(prefix))

            heading = row("BBC")
            self.assertFalse(heading.flags() & Qt.ItemFlag.ItemIsSelectable)
            button = library.record_list.itemWidget(heading)
            animation = button.findChild(QVariantAnimation)
            episode = row("Long episode")
            QTest.mouseMove(library.record_list.viewport(), library.record_list.visualItemRect(episode).center())
            self.assertEqual(
                library.record_list.viewport().cursor().shape(), Qt.CursorShape.PointingHandCursor
            )
            full_height = library.record_list.visualItemRect(episode).height()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            animation.setCurrentTime(animation.duration() // 2)
            self.assertFalse(episode.isHidden())
            self.assertGreater(library.record_list.visualItemRect(episode).height(), 0)
            self.assertLess(library.record_list.visualItemRect(episode).height(), full_height)
            animation.setCurrentTime(0)
            self.assertTrue(episode.isHidden())
            self.assertFalse(row("Tea").isHidden())
            self.assertFalse(row("Interview").isHidden())
            self.assertEqual(saved, [["folder/BBC"]])
            self.assertEqual(opened, [])

            library.set_records(store.list_records(), cloud_folders=folders)
            self.assertTrue(row("Long episode").isHidden())
            library.search.setText("Long")
            self.assertFalse(row("Long episode").isHidden())
            library.search.clear()
            self.assertTrue(row("Long episode").isHidden())
            button = library.record_list.itemWidget(row("BBC"))
            animation = button.findChild(QVariantAnimation)
            button.click()
            animation.setCurrentTime(animation.duration() // 2)
            episode = row("Long episode")
            partial_height = library.record_list.visualItemRect(episode).height()
            self.assertGreater(partial_height, 0)
            self.assertLess(partial_height, full_height)
            button.click()
            self.assertEqual(library.record_list.visualItemRect(episode).height(), partial_height)
            animation.setCurrentTime(0)
            self.assertTrue(episode.isHidden())
            button.click()
            self.assertEqual(saved[-1], [])
            library.set_records(store.list_records(), cloud_folders=folders)
            self.assertFalse(row("Long episode").isHidden())

    def test_history_follows_finder_moves_and_opens_nested_cloud_materials(self):
        root = self.cloud_root.parent
        category = self.cloud_recordings / "英语" / "采访"
        category.mkdir(parents=True)

        def make_package(folder, title, *, episode=None):
            folder.mkdir()
            media = folder / "audio.wav"
            with wave.open(str(media), "wb") as track:
                track.setparams((1, 2, 8_000, 0, "NONE", "not compressed"))
                track.writeframes(b"\0" * 16_000)
            metadata = {"source": str(media), "title": title}
            if episode is not None:
                metadata["bbc_episode"] = {"id": episode, "title": title}
            result = folder / "transcript.json"
            result.write_text(json.dumps({
                "metadata": metadata, "segments": [{"start": 0, "end": 1, "text": "Test"}],
            }), encoding="utf-8")
            return result, media

        package = self.cloud_recordings / "BBC-6ME-240101"
        result, media = make_package(package, "旧节目", episode="240101")
        history = HistoryStore(root / "history.json")
        indexed = history.upsert(title="旧节目", result_path=result, media_path=media)
        make_package(category / "访谈原始资料", "新访谈")
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(history, settings)
        self.addCleanup(self.close_cloud_reader, window)
        rows = window.library.record_list

        def entries():
            return [rows.item(i).text().splitlines()[0] for i in range(rows.count())]

        self.assertEqual(entries(), ["英语", "采访", "新访谈", "旧节目"])
        self.assertEqual(window.library.cloud_folder(indexed.id), package)
        moved = package.rename(category / package.name)
        window._marks_foreground(Qt.ApplicationState.ApplicationActive)
        self.assertEqual(entries(), ["英语", "采访", "新访谈", "旧节目"])
        self.assertTrue(rows.item(3).text().splitlines()[1].startswith("2024-01-01"))
        self.assertEqual(window.library.cloud_folder(indexed.id), moved)
        self.assertEqual(window._bbc_result("240101"), moved / result.name)
        self.assertEqual(rows.item(3).data(Qt.ItemDataRole.UserRole), indexed.id)
        window._open_history_record(indexed.id)
        self.assertEqual(window.media_player.source().toLocalFile(), str(moved / media.name))
        self.assertEqual(window.reader_title.fullText(), "旧节目")
        self.assertEqual(history.get(indexed.id).created_at, indexed.created_at)

        with patch.object(window.media_player, "play"):
            window._play_history_record(rows.item(2).data(Qt.ItemDataRole.UserRole))
        self.assertEqual(window.media_player.source().toLocalFile(), str(category / "访谈原始资料" / media.name))
        self.assertEqual(window.reader_title.fullText(), "新访谈")

    def test_bbc_batch_skips_imported_and_continues_after_episode_failure(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-"
        episodes = [Episode(identity, identity, base + identity) for identity in ("261126", "261119", "261112")]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "sample.mp3"
            audio.write_bytes(b"sample audio")
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.output_edit.setText(str(root / "output"))
            original_lookup = window._bbc_result

            def resolve_episode_by_url(url, selected, *, report=None):
                if url == episodes[1].url:
                    raise RuntimeError("音频暂不可用")
                return selected

            with (
                patch.object(window.settings, "setValue"),
                patch.object(window, "_bbc_result", side_effect=lambda identity, programme:
                      root / "existing.json" if identity == "261126" else original_lookup(identity, programme)),
                patch("desktop_app.resolve_episode", side_effect=resolve_episode_by_url) as resolve,
                patch("desktop_app.download_episode_audio", return_value=audio),
                patch("desktop_app.transcribe", return_value=(
                    [TranscriptSegment(0.0, 1.0, "Hello!")], [], {"source": str(audio)},
                )),
                patch("desktop_app.CLOUD_ROOT", root / "cloud"),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", root / "cloud" / "转写资料"),
                patch("desktop_app.RECORDINGS_DIR", root / "output"),
            ):
                window._prepare_bbc_selection(episodes)
                self.assertEqual(window.start_button.text(), "导入 2 期")
                window.start_transcription()
                for _ in range(100):
                    if window._bbc_batch is None:
                        break
                    QTest.qWait(20)
                self.assertIsNone(window.thread)
                self.assertCountEqual([call.args[0] for call in resolve.call_args_list], [e.url for e in episodes[1:]])
                self.assertEqual([record.title for record in window.history_store.list_records()], ["261112"])
                self.assertIn("1 / 2", window.execution_description.text())
                self.assertIn("261119：音频暂不可用", window.log_edit.toPlainText())

    def test_bbc_batch_overlaps_downloads_with_ordered_transcription_and_reuses_model(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-"
        episodes = [Episode(identity, identity, base + identity) for identity in ("261126", "261119", "261112")]
        transcribing_first = Event()
        later_downloads = {episode.id: Event() for episode in episodes[1:]}
        transcribed = []
        models = []

        def download(episode, directory, cancelled):
            if episode.id in later_downloads:
                self.assertTrue(transcribing_first.wait(2))
                later_downloads[episode.id].set()
            return root / episode.id

        def transcribe_episode(**kwargs):
            identity = kwargs["media_path"].name
            models.append(kwargs["model_loader"](kwargs["model_name"]))
            transcribed.append(identity)
            if identity == episodes[0].id:
                transcribing_first.set()
                for started in later_downloads.values():
                    self.assertTrue(started.wait(2))
            return [TranscriptSegment(0.0, 1.0, "Hello!")], [], {}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.output_edit.setText(str(root / "output"))
            with (
                patch.object(window.settings, "setValue"),
                patch.object(window, "_bbc_result", return_value=None),
                patch.object(window, "_sync_bbc_record_in_reader"),
                patch.object(window, "_show_transcript_result"),
                patch("desktop_app.resolve_episode", side_effect=lambda url, episode, **_: episode),
                patch("desktop_app.download_episode_audio", side_effect=download),
                patch("desktop_app.load_whisper_model", return_value=object()) as load,
                patch("desktop_app.transcribe", side_effect=transcribe_episode),
            ):
                window._prepare_bbc_selection(episodes)
                window.start_transcription()
                for _ in range(300):
                    if window._bbc_batch is None:
                        break
                    QTest.qWait(20)
                self.assertIsNone(window.thread)
                self.assertEqual(transcribed, [episode.id for episode in episodes])
                load.assert_called_once()
                self.assertEqual(models, [load.return_value] * len(episodes))
                self.assertIn("3 / 3", window.execution_description.text())

    def test_bbc_programmes_can_import_the_same_date_without_overwriting(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/"
        episodes = [
            Episode("261127", "Six-minute episode", base + "6-minute-english_2026/ep-261127"),
            Episode("261127", "Talking about tea", base + "real-easy-english/261127"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.mp3"
            source.write_bytes(b"sample audio")
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.output_edit.setText(str(root / "output"))
            with (
                patch.object(window, "_show_transcript_result"),
                patch("desktop_app.resolve_episode", side_effect=episodes),
                patch("desktop_app.download_episode_audio", return_value=source),
                patch("desktop_app.transcribe", return_value=(
                    [TranscriptSegment(0.0, 1.0, "Hello!")], [], {"source": str(source)},
                )),
                patch("desktop_app.CLOUD_ROOT", root / "cloud"),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", root / "cloud" / "转写资料"),
                patch("desktop_app.RECORDINGS_DIR", root / "output"),
            ):
                for episode in episodes:
                    window.set_source(episode.url)
                    self.assertEqual(window.output_name_edit.text(), episode.folder)
                    worker = TranscriptionWorker(episode.url, "small", "en", root / "output", False, None)
                    worker.completed.connect(window._on_completed)
                    worker.run()
                self.assertEqual(len(window.history_store.list_records()), 2)
                self.assertEqual(window._bbc_result("261127").parent.name, "BBC-6ME-261127")
                self.assertEqual(window._bbc_result("261127", REAL_EASY_ENGLISH).parent.name, "BBC-REE-261127")
                mobile = root / "cloud" / "转写资料" / episodes[1].folder / "transcript.json"
                self.assertEqual(json.loads(mobile.read_text())["metadata"]["bbc_episode"]["programme"],
                                 "real-easy-english")

    def test_bbc_batch_cancellation_does_not_start_next_episode(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-"
        episodes = [Episode(identity, identity, base + identity) for identity in ("261126", "261119")]
        window = MainWindow()
        self.addCleanup(window.close)
        with (
            patch.object(window, "_bbc_result", return_value=None),
            patch.object(window, "start_transcription") as start,
        ):
            window._prepare_bbc_selection(episodes)
            window._finish_bbc_batch_episode("cancelled")
        start.assert_not_called()
        self.assertIsNone(window._bbc_batch)
        self.assertIn("已停止", window.execution_title.text())

    def test_bbc_batch_keeps_player_and_library_open_during_download_and_completion(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-"
        episodes = [Episode(code, code, base + code) for code in ("261126", "261119")]
        download_started = Event()
        release_download = Event()
        self.addCleanup(release_download.set)

        def download(episode, directory, cancelled):
            download_started.set()
            release_download.wait(3)
            return audio

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "import.mp3"
            audio.touch()
            store = HistoryStore(root / "history.json")
            saved = []
            for name in ("正在听", "先看稿"):
                media = root / f"{name}.mp3"
                media.touch()
                result = root / f"{name}.json"
                result.write_text(json.dumps({
                    "metadata": {"source": str(media)},
                    "segments": [{"start": 0, "end": 3, "text": name}],
                }), encoding="utf-8")
                saved.append(store.upsert(title=name, result_path=result, media_path=media))
            window = MainWindow(store)
            self.addCleanup(window.close)
            window.output_edit.setText(str(root / "output"))
            window._open_history_record(saved[0].id)
            with (
                patch.object(window.settings, "setValue"),
                patch.object(window, "_bbc_result", return_value=None),
                patch.object(window, "_sync_bbc_record_in_reader"),
                patch.object(window.media_player, "stop", wraps=window.media_player.stop) as stop,
                patch.object(window.media_player, "pause", wraps=window.media_player.pause) as pause,
                patch("desktop_app.resolve_episode", side_effect=lambda url, episode, **_: episode),
                patch("desktop_app.download_episode_audio", side_effect=download),
                patch("desktop_app.transcribe", return_value=([TranscriptSegment(0, 1, "Imported")], [], {})),
            ):
                window._prepare_bbc_selection(episodes)
                window.start_button.click()
                try:
                    self.assertTrue(download_started.wait(2))
                    self.assertTrue(window.execution_page.isHidden())
                    window.library.search.setText(saved[1].title)
                    window.library.record_list.itemClicked.emit(window.library.record_list.currentItem())
                    self.assertEqual(window.reader_title.fullText(), saved[1].title)
                    self.assertEqual(window.media_player.source().toLocalFile(), saved[1].media_path)
                    stop.reset_mock()
                    window.task_button.click()
                    self.assertFalse(window.execution_page.isHidden())
                    self.assertIs(window.task_pages.currentWidget(), window.task_details)
                    self.assertEqual(window.task_queue.item(0).text(), episodes[1].title)
                    window.task_button.click()
                finally:
                    release_download.set()
                    for _ in range(150):
                        if window.thread is None:
                            break
                        QTest.qWait(20)
                self.assertIsNone(window.thread)
                self.assertIs(window.page_stack.currentWidget(), window.reader_page)
                self.assertTrue(window.execution_page.isHidden())
                self.assertEqual(window.reader_title.fullText(), saved[1].title)
                self.assertEqual(window.media_player.source().toLocalFile(), saved[1].media_path)
                self.assertEqual(window._transcript_items[0]["text"], saved[1].title)
                self.assertEqual(window.source_edit.text(), episodes[1].url)
                self.assertEqual(window.task_button.text(), "转写任务")
                self.assertIn("2 / 2", window.execution_description.text())
                self.assertIs(window.task_pages.currentWidget(), window.task_details)
                stop.assert_not_called()
                pause.assert_not_called()
                window.library.search.clear()
                listed = [
                    window.library.record_list.item(row).text()
                    for row in range(window.library.record_list.count())
                ]
                self.assertTrue(all(any(text.startswith(e.id + "\n") for text in listed) for e in episodes))
                window.reader_play_button.click()
                self.assertEqual(window.media_player.source().toLocalFile(), saved[1].media_path)

    def test_bbc_batch_stop_cancels_queued_download_and_signals_active_downloads(self):
        base = "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-"
        episodes = [Episode(identity, identity, base + identity) for identity in ("261126", "261119", "261112")]
        started = {episode.id: Event() for episode in episodes}
        cancelled_downloads = {episode.id: Event() for episode in episodes[:2]}
        release = Event()
        batch = BbcBatch(len(episodes), episodes[1:])

        def download(source, episode, cancelled):
            started[episode.id].set()
            release.wait(2)
            if cancelled():
                cancelled_downloads[episode.id].set()
            raise RuntimeError("操作已取消。")

        with patch("desktop_app._prepare_bbc_audio", side_effect=download):
            first = batch.prepare_download(episodes[0])
            try:
                self.assertTrue(started[episodes[0].id].wait(2))
                self.assertTrue(started[episodes[1].id].wait(2))
                self.assertEqual(batch.active_prefetch_numbers, [2])
            finally:
                batch.close_downloads()
                release.set()
            with self.assertRaisesRegex(RuntimeError, "操作已取消"):
                first.result(timeout=2)
            for cancelled in cancelled_downloads.values():
                self.assertTrue(cancelled.wait(2))
        self.assertFalse(started[episodes[2].id].is_set())

    def test_link_dialog_buttons_keep_their_visual_roles(self):
        dialog = LinkImportDialog()

        self.assertEqual(dialog.import_button.objectName(), "dialogPrimaryButton")
        self.assertEqual(dialog.cancel_button.objectName(), "dialogSecondaryButton")
        self.assertTrue(dialog.import_button.isDefault())
        self.assertFalse(dialog.cancel_button.autoDefault())
        self.assertFalse(dialog.import_button.isEnabled())
        self.assertEqual(
            dialog.cancel_button.cursor().shape(), Qt.CursorShape.PointingHandCursor
        )
        self.assertEqual(dialog.import_button.cursor().shape(), Qt.CursorShape.ArrowCursor)

        dialog.url_edit.setText("https://example.com/video")
        self.assertEqual(
            dialog.import_button.cursor().shape(), Qt.CursorShape.PointingHandCursor
        )

    def test_desktop_language_is_fixed_to_english(self):
        self.assertEqual(DESKTOP_LANGUAGE, "en")

    def test_brand_name_preserves_legacy_internal_name(self):
        window = MainWindow()

        self.assertEqual(APP_DISPLAY_NAME, "声迹")
        self.assertEqual(window.windowTitle(), "" if sys.platform == "darwin" else "声迹")
        self.assertEqual(INTERNAL_APP_NAME, "本地音视频转文字")
        self.assertFalse(window.windowIcon().isNull())

    def test_mac_integrates_navigation_with_window_controls(self):
        expanded_area = getattr(Qt.WindowType, "ExpandedClientAreaHint", None)
        if self.app.platformName() != "cocoa" or expanded_area is None:
            self.skipTest("requires expanded Cocoa window chrome")
        window = MainWindow()
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        self.assertFalse(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(window.windowHandle().flags() & expanded_area)
        header = window.library_toggle.parentWidget()
        self.assertEqual(header.objectName(), "macTitleBar")
        self.assertEqual(header.mapTo(window, header.rect().topLeft()).y(), 0)
        self.assertIs(window.header_title.parentWidget(), header)
        self.assertIs(window.task_button.parentWidget(), header)
        self.assertEqual(window.header_title.mapToGlobal(window.header_title.rect().topLeft()).x(),
                         window.main_area.mapToGlobal(window.main_area.rect().topLeft()).x())

        window.setGeometry(80, 85, 950, 640)
        self.app.processEvents()
        original_geometry = window.geometry()
        with patch("desktop_app.mac_title_bar_double_click_action", return_value="Maximize"):
            QTest.mouseDClick(header, Qt.MouseButton.LeftButton)
            QTest.mouseRelease(header, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(window.geometry(), window.screen().availableGeometry())
            QTest.mouseDClick(header, Qt.MouseButton.LeftButton)
            QTest.mouseRelease(header, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(window.geometry(), original_geometry)

        window.library_toggle.click()
        QTest.qWait(260)
        self.assertTrue(window.library.isHidden())
        self.assertGreater(window.header_title.geometry().left(),
                           window.library_toggle.geometry().right())

    def test_mac_sidebar_dividers_keep_their_appearance_on_hover(self):
        if self.app.platformName() != "cocoa" or not hasattr(Qt.WindowType, "ExpandedClientAreaHint"):
            self.skipTest("requires expanded Cocoa window chrome")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        window.show()
        QTest.qWait(20)
        central = window.centralWidget()

        def divider_pixels(splitter):
            grab = central.grab()
            handle = splitter.handle(1)
            x = splitter.mapTo(central, QPoint(splitter.divider_position(), 0)).x()
            body_y = handle.mapTo(central, QPoint()).y() + 10
            image = grab.toImage()
            scale = grab.devicePixelRatio()
            return [image.pixelColor(round(x * scale), round(y * scale))
                    for y in (16, body_y, central.height() - 3)]

        for panel, splitter in (("library", window.library_splitter), ("tasks", window.task_splitter)):
            with self.subTest(panel=panel):
                if panel == "tasks":
                    window.task_button.click()
                    QTest.qWait(20)
                    self.assertTrue(window.execution_page.isVisible())
                idle = divider_pixels(splitter)
                self.assertEqual(idle, [idle[0]] * 3)
                self.assertNotEqual(idle[0], Qt.GlobalColor.white)

                handle = splitter.handle(1)
                handle.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                self.app.sendEvent(handle, QEvent(QEvent.Type.Enter))
                self.app.processEvents()
                self.assertEqual(divider_pixels(splitter), idle)

                handle.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                self.app.sendEvent(handle, QEvent(QEvent.Type.Leave))
                self.app.processEvents()
                self.assertEqual(divider_pixels(splitter), idle)

        window.task_button.click()
        QTest.qWait(20)
        self.assertEqual(divider_pixels(window.task_splitter)[0], Qt.GlobalColor.white)

    def test_mac_switches_between_listening_and_shared_notes(self):
        if self.app.platformName() != "cocoa":
            self.skipTest("requires the Mac workspace rail")
        with tempfile.TemporaryDirectory() as directory:
            cloud = Path(directory)
            notes = cloud / "英语笔记"
            notes.mkdir()
            (notes / "听写.md").write_text("# 听写\n\n今天的例句。", encoding="utf-8")
            (notes / "语法.md").write_text("# 语法", encoding="utf-8")
            with patch("desktop_app.CLOUD_ROOT", cloud):
                window = MainWindow(HistoryStore(cloud / "history.json"))
                window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
                self.addCleanup(window.close)
                window.show()
                self.app.processEvents()
                listening_page = window.page_stack.currentWidget()
                stack = window._workspace_stack
                self.assertIs(stack.currentWidget(), window.library_splitter)

                window._workspace_buttons.button(0).click()
                library = window._notes_workspace
                self.assertIs(stack.currentWidget(), library)
                self.assertTrue(window.task_button.isHidden())
                self.assertEqual(library.list.count(), 2)
                library.search.setText("听写")
                self.assertEqual(library.list.count(), 1)
                library.list.setCurrentRow(0)
                self.assertIn("今天的例句。", library.preview.toPlainText())

                window._workspace_buttons.button(1).click()
                self.assertIs(stack.currentWidget(), window.library_splitter)
                self.assertIs(window.page_stack.currentWidget(), listening_page)
                self.assertFalse(window.task_button.isHidden())
                window._workspace_buttons.button(0).click()
                self.assertEqual(library.search.text(), "听写")
                self.assertIn("今天的例句。", library.preview.toPlainText())

    def test_notes_preview_styles_quotes_without_styling_inline_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = QImage(1286, 1468, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.white)
            self.assertTrue(image.save(str(root / "diagram.png")))
            preview = NotesPreview(root)

            preview.set_markdown(
                "# Heading\n\n> Question\n问题\n\nAnswer\n\n"
                "![Diagram](diagram.png)\n\n> Second question\n",
                root / "note.md",
            )

            frames = list(_quote_frames(preview.document().rootFrame()))
            self.assertEqual(
                [frame.firstCursorPosition().block().text() for frame in frames],
                ["Question\u2028问题", "Second question"],
            )

    def test_notes_preview_fits_large_images_after_resize(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = QImage(1600, 900, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.white)
            self.assertTrue(image.save(str(root / "diagram.png")))
            preview = NotesPreview(root)
            self.addCleanup(preview.close)
            preview.show()
            sections = ("> Question\n问题\n\n" + ("A long answer. " * 12 + "\n\n") * 5) * 14
            before_image = "Text immediately before the image."
            after_image = "Text immediately after the image."
            preview.set_markdown(
                sections + f"{before_image}\n\n![Diagram](diagram.png)\n\n{after_image}\n\n"
                "> ![Diagram](diagram.png)\n\n"
                "| Diagram | Diagram |\n| --- | --- |\n| ![](diagram.png) | ![](diagram.png) |\n",
                root / "note.md",
            )
            document = preview.document()
            layout = document.documentLayout()
            before = document.find(before_image).block()
            diagram = before.next()
            after = diagram.next()
            self.assertEqual(after.text(), after_image)
            heights = []
            for width in (600, 320, 900):
                preview.resize(width, 500)
                self.app.processEvents()
                self.assertEqual(preview.horizontalScrollBar().maximum(), 0)
                block = document.firstBlock()
                while block.isValid():
                    if block.text():
                        self.assertGreater(layout.blockBoundingRect(block).height(), 0, block.text())
                    block = block.next()
                image_rect = layout.blockBoundingRect(diagram)
                self.assertLess(image_rect.top() - layout.blockBoundingRect(before).bottom(), 30)
                self.assertLess(layout.blockBoundingRect(after).top() - image_rect.bottom(), 30)
                heights.append(image_rect.height())
            self.assertLess(heights[1], heights[0])
            self.assertLess(heights[0], heights[2])

    def test_notes_preview_groups_code_lines_under_one_background(self):
        preview = NotesPreview(Path.cwd())
        self.addCleanup(preview.close)
        preview.resize(500, 500)
        preview.show()
        preview.set_markdown(
            "```python\nfirst\n\n    second\n```\n\n    third\n    fourth\n",
            Path.cwd() / "note.md",
        )
        frames = preview.document().rootFrame().childFrames()
        self.assertEqual(len(frames), 2)
        screen = preview.viewport().grab().toImage()
        scale = screen.devicePixelRatio()
        for frame, expected in zip(frames, ("first\n\n    second", "third\nfourth")):
            self.assertIsInstance(frame, QTextTable)
            self.assertEqual(frame.frameFormat().background().color().name(), "#f3f5f6")
            cursor = frame.firstCursorPosition()
            first_y = preview.cursorRect(cursor).center().y()
            cursor.setPosition(frame.lastPosition(), cursor.MoveMode.KeepAnchor)
            self.assertEqual(cursor.selectedText().replace("\u2029", "\n"), expected)
            last_y = preview.cursorRect(cursor).center().y()
            self.assertTrue(all(
                screen.pixelColor(round(150 * scale), round(y * scale)).name() == "#f3f5f6"
                for y in range(first_y, last_y + 1)
            ))

    def test_notes_workspace_groups_files_in_a_directory_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Z 首页.md").write_text("# 首页", encoding="utf-8")
            (root / "a 首页.md").write_text("# 首页", encoding="utf-8")
            nested = root / "课程" / "第一周"
            nested.mkdir(parents=True)
            (nested / "听写.md").write_text("# 听写\n\n今天的例句。", encoding="utf-8")
            (root / "课程" / "讲义.pdf").write_bytes(b"not a real PDF")
            (root / "课程" / "a.md").write_text("# 课程", encoding="utf-8")
            for folder in (root / "课程" / "第二周", root / "资料"):
                folder.mkdir()
                (folder / "a.md").write_text("# 笔记", encoding="utf-8")
            workspace = NotesWorkspace(root)
            workspace.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
            self.addCleanup(workspace.close)

            workspace.refresh()

            self.assertEqual(workspace.list.count(), 7)
            self.assertEqual(
                [workspace.list.topLevelItem(i).text(0) for i in range(workspace.list.topLevelItemCount())],
                ["课程", "资料", "a 首页", "Z 首页"],
            )
            course = workspace.list.topLevelItem(0)
            self.assertEqual(
                [course.child(i).text(0) for i in range(course.childCount())],
                ["第一周", "第二周", "a", "讲义 · PDF"],
            )
            self.assertEqual(course.child(0).child(0).text(0), "听写")

            workspace.resize(700, 400)
            workspace.show()
            self.app.processEvents()
            tree = workspace.list
            row = tree.visualItemRect(course)
            QTest.mouseMove(tree.viewport(), row.center())
            self.assertEqual(tree.viewport().cursor().shape(), Qt.CursorShape.PointingHandCursor)
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=row.center())
            self.assertTrue(course.isExpanded())
            QTest.qWait(TREE_ANIMATION_MS + 20)
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=row.center())
            QTest.qWait(TREE_ANIMATION_MS + 20)
            self.assertFalse(course.isExpanded())
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=row.center())
            self.assertTrue(course.isExpanded())
            self.assertFalse(course.isSelected())

            workspace.search.setText("听写")
            self.assertEqual(workspace.list.count(), 1)
            self.assertEqual(workspace.list.topLevelItemCount(), 1)
            course = workspace.list.topLevelItem(0)
            self.assertTrue(course.isExpanded())
            week = course.child(0)
            self.assertTrue(week.isExpanded())
            workspace.list.setCurrentItem(week.child(0))
            self.assertIn("今天的例句。", workspace.preview.toPlainText())

    def test_elided_title_adapts_to_available_width(self):
        title = "A very long transcription title that should adapt to the window"
        label = ElidedLabel(title)
        label.show()

        label.resize(130, 30)
        self.app.processEvents()
        narrow_text = label.text()
        label.resize(1000, 30)
        self.app.processEvents()

        self.assertTrue(narrow_text.endswith("…"))
        self.assertEqual(label.text(), title)
        self.assertEqual(label.fullText(), title)
        self.assertEqual(label.toolTip(), title)

    def test_initial_state_shows_library_and_keeps_tasks_closed(self):
        window = MainWindow()

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        self.assertTrue(window.execution_page.isHidden())
        self.assertFalse(window.workspace_page.isVisibleTo(window))
        self.assertEqual(window.initial_content.width(), 760)
        self.assertEqual(window.drop_area.height(), 244)
        self.assertEqual(window.library_toggle.text(), "")
        self.assertFalse(window.library_toggle.icon().isNull())
        self.assertEqual(window.library_toggle.accessibleName(), "收起转写记录")
        self.assertIs(window.new_transcription_button.parentWidget(), window.library)
        self.assertEqual(window.new_transcription_button.text(), "新建转写")
        self.assertFalse(window.new_transcription_button.icon().isNull())
        file_menu = window.menuBar().actions()[0].menu()
        self.assertIn(window.open_result_action, file_menu.actions())
        self.assertEqual(window.open_result_action.text(), "打开已有转写…")
        self.assertFalse(window.home_brand_icon.pixmap().isNull())

    def test_home_content_stays_readable_in_wide_window_without_animation(self):
        window = MainWindow()
        window.resize(1800, 900)
        window._show_new_transcription()
        window.show()
        self.app.processEvents()

        self.assertEqual(window.initial_content.width(), 760)

        self.assertFalse(hasattr(window, "_home_animations"))
        self.assertIsNone(window.home_header.graphicsEffect())
        self.assertIsNone(window.home_footer.graphicsEffect())
        window.close()

    def test_home_import_actions_do_not_overlap(self):
        window = MainWindow()
        window._show_new_transcription()
        window.show()
        self.app.processEvents()

        primary = window.drop_area.choose_file_button.geometry()
        secondary = window.drop_area.findChild(
            QPushButton, "homeSecondaryButton"
        ).geometry()

        self.assertLessEqual(primary.right(), secondary.left())
        self.assertEqual(primary.top(), secondary.top())
        self.assertEqual(primary.height(), secondary.height())
        window.close()

    def test_home_privacy_note_stays_compact(self):
        window = MainWindow()
        window._show_new_transcription()
        window.show()
        self.app.processEvents()

        privacy_note = window.drop_area.findChild(QLabel, "privacyNote")

        self.assertLess(privacy_note.width(), window.drop_area.width() // 2)
        self.assertEqual(
            privacy_note.geometry().center().x(),
            window.drop_area.stack.currentWidget().rect().center().x(),
        )
        window.close()

    def test_existing_result_opens_reader_with_recorded_media(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            history_store = HistoryStore(folder / "history.json")
            window = MainWindow(history_store)
            media_path = folder / "meeting.mp3"
            media_path.write_bytes(b"")
            result_path = folder / "meeting.json"
            result_path.write_text(
                json.dumps(
                    {
                        "metadata": {"source": str(media_path)},
                        "segments": [
                            {"start": 1.0, "end": 2.5, "text": "Hello."}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            opened = window._open_existing_result_path(result_path)

            self.assertTrue(opened)
            self.assertIs(window.page_stack.currentWidget(), window.reader_page)
            self.assertEqual(window.transcript_list.count(), 1)
            self.assertEqual(window.reader_title.text(), "meeting")
            self.assertEqual(window._reader_output_dir, folder.resolve())
            self.assertEqual(window.source_edit.text(), "")
            self.assertEqual(window.media_player.source().toLocalFile(), str(media_path.resolve()))
            records = history_store.list_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].title, "meeting")

    def test_listening_chapters_seek_without_starting_playback(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(self.close_cloud_reader, window)
        media = root / "sample.wav"
        with wave.open(str(media), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(bytes(8 * 8000 * 2))
        result = root / "sample.json"
        segments = [
            {"start": 0, "end": 2, "text": "Opening."},
            {"start": 3, "end": 7, "text": "Main & Q&A."},
        ]
        result.write_text(json.dumps({
            "metadata": {"source": media.name},
            "segments": segments,
            "chapters": [
                {"title": "Main & Q&A", "start": 2.5, "end": 7},
                {"title": "Opening", "start": 0, "end": 2},
                {"title": "Invalid", "start": 5, "end": 4},
                {"title": "Beyond audio", "start": 9, "end": 10},
            ],
        }), encoding="utf-8")
        self.assertTrue(window._open_existing_result_path(result))
        for _ in range(100):
            if window._player_duration and window.media_player.isSeekable():
                break
            QTest.qWait(20)
        self.assertEqual(window._player_duration, 8000)
        self.assertFalse(window.chapters_button.isHidden())
        window.chapters_menu.aboutToShow.emit()
        opening, main, beyond = window.chapters_menu.actions()
        self.assertEqual([opening.text(), main.text()], ["00:00    Opening", "00:02    Main && Q&&A"])
        self.assertTrue(opening.isChecked())
        self.assertFalse(beyond.isEnabled())
        with patch.object(window.transcript_list, "center_playback_row") as center:
            main.trigger()
            center.assert_called_once_with(1)
        self.assertEqual(window.media_player.position(), 2500)
        self.assertNotEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PlayingState)
        window.chapters_menu.aboutToShow.emit()
        self.assertTrue(main.isChecked())
        self.assertFalse(opening.isChecked())

        legacy = root / "legacy.json"
        legacy.write_text(json.dumps(segments), encoding="utf-8")
        self.assertTrue(window._open_existing_result_path(legacy, fallback_media=media))
        self.assertTrue(window.chapters_button.isHidden())
        self.assertEqual(window.chapters_menu.actions(), [])

    def test_history_menu_renames_record_and_preserves_title_on_reimport(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            store = HistoryStore(folder / "history.json")
            window = MainWindow(store)
            self.addCleanup(window.close)
            media = folder / "meeting.mp3"
            media.touch()
            result = folder / "meeting.json"
            result.write_text(json.dumps({
                "metadata": {"source": str(media)},
                "segments": [{"start": 0, "end": 1, "text": "Hello"}],
            }), encoding="utf-8")
            self.assertTrue(window._open_existing_result_path(result))
            original, = store.list_records()

            class RenameMenu(QMenu):
                def exec(self, _position):
                    return next(action for action in self.actions() if action.text() == "修改标题…")

            def enter_title(dialog):
                edit = dialog.findChild(QLineEdit)
                save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
                self.assertEqual(edit.text(), original.title)
                edit.setText("  ")
                self.assertFalse(save.isEnabled())
                edit.setText("  项目复盘  ")
                save.click()
                return dialog.result()

            class RenameDialog(QDialog):
                def exec(self):
                    return enter_title(self)

            records = window.library.record_list
            position = records.visualItemRect(records.currentItem()).center()
            with patch("desktop_app.QMenu", RenameMenu), patch("desktop_app.QDialog", RenameDialog):
                records.customContextMenuRequested.emit(position)

            renamed = HistoryStore(store.path).get(original.id)
            self.assertEqual(renamed.title, "项目复盘")
            self.assertEqual(renamed.created_at, original.created_at)
            self.assertEqual(renamed.last_opened_at, original.last_opened_at)
            self.assertEqual(renamed.result_path, original.result_path)
            self.assertEqual(renamed.media_path, original.media_path)
            self.assertEqual(records.currentItem().text().splitlines()[0], renamed.title)
            self.assertEqual(window.reader_title.fullText(), renamed.title)
            self.assertEqual(window.playing_title.fullText(), renamed.title)

            self.assertTrue(window._open_existing_result_path(result))
            self.assertEqual(store.get(original.id).title, renamed.title)
            self.assertEqual(window.reader_title.fullText(), renamed.title)
            self.assertEqual(len(store.list_records()), 1)

    def test_history_click_switches_and_plays_only_when_record_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            store = HistoryStore(folder / "history.json")
            saved = []
            for title in ("First", "Second"):
                media = folder / f"{title}.mp3"
                media.touch()
                result = folder / f"{title}.json"
                result.write_text(json.dumps({
                    "metadata": {"source": str(media)},
                    "segments": [{"start": 0, "end": 1, "text": title}],
                }), encoding="utf-8")
                saved.append(store.upsert(title=title, result_path=result, media_path=media))
            window = MainWindow(store)
            self.assertEqual(window.header_title.fullText(), "")
            self.addCleanup(window.close)
            window._open_history_record(saved[0].id)
            window.library.search.setText(saved[1].title)
            window.show()
            self.app.processEvents()

            records = window.library.record_list
            position = records.visualItemRect(records.currentItem()).center()
            with patch.object(window.media_player, "play") as play:
                QTest.mouseClick(records.viewport(), Qt.MouseButton.LeftButton, pos=position)
                self.assertEqual(window.reader_title.fullText(), saved[1].title)
                self.assertEqual(window.media_player.source().toLocalFile(), saved[1].media_path)
                self.assertEqual(window.playing_title.fullText(), saved[1].title)
                self.assertEqual(window.header_title.fullText(), saved[1].title)
                play.assert_called_once_with()

                position = records.visualItemRect(records.currentItem()).center()
                QTest.mouseClick(records.viewport(), Qt.MouseButton.LeftButton, pos=position)
                play.assert_called_once_with()

    def test_history_playback_resumes_position_after_switching_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            records = []
            for title in ("First", "Second"):
                media = root / f"{title}.wav"
                with wave.open(str(media), "wb") as samples:
                    samples.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    samples.writeframes(bytes(8 * 8000 * 2))
                result = root / f"{title}.json"
                result.write_text(json.dumps({
                    "metadata": {"source": str(media)},
                    "segments": [{"start": 0, "end": 8, "text": title}],
                }), encoding="utf-8")
                records.append(store.upsert(title=title, result_path=result, media_path=media))
            window = MainWindow(store)
            self.addCleanup(window.close)
            window.settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window.audio_output.setMuted(True)

            def wait_until(predicate):
                for _ in range(100):
                    if predicate():
                        return
                    QTest.qWait(20)
                self.assertTrue(predicate())

            window.library.open_requested.emit(records[0].id)
            wait_until(window.media_player.isSeekable)
            window.media_player.pause()
            window.media_player.setPosition(3200)
            wait_until(lambda: window.media_player.position() == 3200)
            window.library.open_requested.emit(records[0].id)
            self.assertEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PausedState)
            self.assertEqual(window.media_player.position(), 3200)

            window.show()
            self.app.processEvents()
            record_list = window.library.record_list
            second_item = next(
                record_list.item(row) for row in range(record_list.count())
                if record_list.item(row).data(Qt.ItemDataRole.UserRole) == records[1].id
            )
            QTest.mouseClick(
                record_list.viewport(), Qt.MouseButton.LeftButton,
                pos=record_list.visualItemRect(second_item).center(),
            )
            self.assertEqual(window.media_player.source().toLocalFile(), records[1].media_path)
            wait_until(lambda: window.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
            self.assertIs(self.app.focusWidget(), record_list)
            QTest.keyClick(record_list, Qt.Key.Key_Space)
            self.assertEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PausedState)
            QTest.keyClick(record_list, Qt.Key.Key_Space)
            self.assertEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PlayingState)

            search = window.library.search
            search.setFocus()
            QTest.keyClick(search, Qt.Key.Key_Space)
            self.assertEqual(search.text(), " ")
            self.assertEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PlayingState)

            window.library.open_requested.emit(records[0].id)
            wait_until(lambda: window.media_player.isSeekable() and window.media_player.position() >= 3200)
            self.assertEqual(window.header_title.fullText(), records[0].title)
            self.assertEqual(window.media_player.playbackState(), QMediaPlayer.PlaybackState.PlayingState)
            window.close()

    def test_completed_transcription_is_added_to_history(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            history_store = HistoryStore(folder / "history.json")
            window = MainWindow(history_store)
            media_path = folder / "interview.m4a"
            media_path.write_bytes(b"")
            result_path = folder / "interview.json"
            result_path.write_text(
                json.dumps(
                    {
                        "metadata": {
                            "source": str(media_path),
                            "duration_seconds": 42.0,
                            "language": "en",
                            "model": "small",
                        },
                        "segments": [
                            {"start": 0.0, "end": 2.0, "text": "Hello."}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            window._on_completed(
                [str(result_path)],
                str(folder),
                str(media_path),
                [{"start": 0.0, "end": 2.0, "text": "Hello."}],
            )

            records = history_store.list_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].title, "interview")
            self.assertEqual(records[0].duration_seconds, 42.0)
            self.assertEqual(records[0].segment_count, 1)
            self.assertEqual(window.reader_title.text(), "interview")

    def test_history_record_opens_without_selecting_json_again(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            history_store = HistoryStore(folder / "history.json")
            media_path = folder / "lesson.mp3"
            media_path.write_bytes(b"")
            result_path = folder / "lesson.json"
            result_path.write_text(
                json.dumps(
                    {
                        "metadata": {"source": str(media_path)},
                        "segments": [
                            {"start": 0.0, "end": 1.0, "text": "Listen."}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            record = history_store.upsert(
                title="Lesson",
                result_path=result_path,
                media_path=media_path,
                segment_count=1,
            )
            window = MainWindow(history_store)
            window.library.search.setText(record.title)
            window.library.record_list.itemClicked.emit(window.library.record_list.currentItem())

            self.assertIs(window.page_stack.currentWidget(), window.reader_page)
            self.assertEqual(window.transcript_list.count(), 1)
            self.assertEqual(window.reader_title.text(), "Lesson")
            self.assertEqual(window.library._current_record_id(), record.id)

    def test_dialogue_result_includes_speaker_name(self):
        items, source = MainWindow._parse_transcript_payload(
            [
                {
                    "start": 0.0,
                    "end": 1.0,
                    "speaker": "说话人 1",
                    "text": "你好。",
                }
            ]
        )

        self.assertIsNone(source)
        self.assertEqual(items[0]["text"], "说话人 1：你好。")

    def test_selecting_source_opens_workspace(self):
        window = MainWindow()

        window.set_source("/tmp/example.mp3")

        self.assertIs(window.page_stack.currentWidget(), window.workspace_page)
        self.assertEqual(window.workspace_source_name.text(), "example.mp3")
        self.assertEqual(window.config_title.text(), "准备转写")
        self.assertEqual(window.control_panel.width(), 760)
        self.assertEqual(window.output_name_edit.text(), "example")

    def test_empty_drop_area_hover_and_click_affordance(self):
        class FakeMouseEvent:
            accepted = False

            def button(self):
                return Qt.MouseButton.LeftButton

            def accept(self):
                self.accepted = True

        window = MainWindow()
        window.drop_area._set_hover_active(True)

        self.assertTrue(window.drop_area._hover_active)
        self.assertEqual(window.drop_area.choose_file_button.minimumHeight(), 40)
        self.assertIsNone(window.drop_area.graphicsEffect())
        self.assertEqual(
            window.drop_area.cursor().shape(), Qt.CursorShape.PointingHandCursor
        )
        event = FakeMouseEvent()
        with patch.object(window.drop_area, "choose_file") as choose_file:
            window.drop_area.mousePressEvent(event)
        choose_file.assert_called_once_with()
        self.assertTrue(event.accepted)

        window.drop_area.show_source("example.mp3", "音频文件")
        self.assertFalse(window.drop_area._hover_active)
        self.assertEqual(
            window.drop_area.cursor().shape(), Qt.CursorShape.ArrowCursor
        )

    def test_link_source_gets_editable_default_output_name(self):
        window = MainWindow()

        with patch.object(window, "_load_link_title"):
            window.set_source("https://www.youtube.com/watch?v=video-123")

        self.assertEqual(window.output_name_edit.text(), "video-123")
        self.assertTrue(window.start_button.isEnabled())

    def test_link_title_replaces_fallback_but_not_user_edit(self):
        window = MainWindow()
        url = "https://www.youtube.com/watch?v=video-123"
        with patch.object(window, "_load_link_title"):
            window.set_source(url)

        window._apply_link_title(url, "A Better Video Title")
        self.assertEqual(window.output_name_edit.text(), "A Better Video Title")
        self.assertEqual(window.workspace_source_name.text(), "A Better Video Title")

        window.output_name_edit.textEdited.emit("My Custom Name")
        window.output_name_edit.setText("My Custom Name")
        window._apply_link_title(url, "A New Remote Title")
        self.assertEqual(window.output_name_edit.text(), "My Custom Name")

    def test_local_and_link_transcriptions_use_the_same_output_layout(self):
        window = MainWindow()
        self.addCleanup(window.close)
        url = "https://example.com/video"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            window.history_store = HistoryStore(root / "history.json")
            for remote in (False, True):
                with self.subTest(remote=remote):
                    task = root / ("remote" if remote else "local")
                    task.mkdir()
                    media = task / "Talk: Part 1.mp3"
                    media.write_bytes(b"sample audio")
                    output = task / "output"
                    cloud = task / "cloud"
                    cloud_recordings = cloud / "转写资料"
                    source = url if remote else str(media)
                    with patch.object(window, "_load_link_title"):
                        window.set_source(source)
                    if remote:
                        window._apply_link_title(url, media.stem)
                    self.assertEqual(window.output_name_edit.text(), "Talk_ Part 1")
                    worker = TranscriptionWorker(
                        source, "small", "en", output, False, None,
                        output_name=window.output_name_edit.text(),
                    )
                    worker.completed.connect(window._on_completed)
                    with (
                        patch("desktop_app.download_audio", return_value=media),
                        patch("desktop_app.transcribe", return_value=(
                            [TranscriptSegment(0.0, 1.0, "Hello!")], [],
                            {"source": str(media)},
                        )),
                        patch("desktop_app.CLOUD_ROOT", cloud),
                        patch("desktop_app.CLOUD_RECORDINGS_DIR", cloud_recordings),
                    ):
                        worker.run()

                    result = output / "Talk_ Part 1"
                    self.assertEqual(window.last_output_dir, result)
                    self.assertTrue((result / "Talk_ Part 1.json").is_file())
                    mobile = cloud_recordings / result.name
                    mobile_media = mobile / media.name
                    self.assertEqual(mobile_media.read_bytes(), b"sample audio")
                    payload = json.loads((mobile / "transcript.json").read_text())
                    self.assertEqual(payload["metadata"]["source"], str(mobile_media))
                    self.assertEqual(media.exists(), not remote)

    def test_output_name_validation_controls_start_action(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window.output_name_edit.setText("meeting/notes")
        self.assertTrue(window.output_name_error.isVisibleTo(window))
        self.assertFalse(window.start_button.isEnabled())

        window.output_name_edit.setText("meeting-notes")
        self.assertFalse(window.output_name_error.isVisibleTo(window))
        self.assertTrue(window.start_button.isEnabled())

    def test_import_video_with_audio_only_saves_playable_audio_and_transcript(self):
        import av
        import numpy as np

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "lesson.mp4"
            with av.open(str(source), "w") as container:
                video = container.add_stream("mpeg4", rate=1)
                video.width = video.height = 32
                audio = container.add_stream("aac", rate=44_100)
                audio.layout = "mono"
                for _ in range(2):
                    picture = av.VideoFrame.from_ndarray(np.zeros((32, 32, 3), dtype=np.uint8), format="rgb24")
                    for packet in video.encode(picture):
                        container.mux(packet)
                    sound = av.AudioFrame.from_ndarray(
                        np.zeros((1, 44_100), dtype=np.float32), format="fltp", layout="mono",
                    )
                    sound.sample_rate = 44_100
                    for packet in audio.encode(sound):
                        container.mux(packet)
                for stream in (video, audio):
                    for packet in stream.encode(None):
                        container.mux(packet)
            original_bytes = source.read_bytes()
            cloud = root / "cloud"
            cloud_recordings = cloud / "转写资料"
            output = root / "output"
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            history = HistoryStore(root / "history.json")
            window = MainWindow(history, settings=settings)
            self.addCleanup(QCoreApplication.sendPostedEvents, window, QEvent.Type.DeferredDelete)
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.close)
            self.addCleanup(window.media_player.setSource, QUrl())
            window.output_edit.setText(str(output))
            window.set_source(str(source))
            self.assertFalse(window.keep_audio_only_check.isHidden())
            self.assertTrue(window.keep_audio_only_check.isChecked())

            def recognize(**options):
                path = options["media_path"]
                self.assertEqual(path.suffix, ".m4a")
                with av.open(str(path)) as extracted:
                    self.assertFalse(extracted.streams.video)
                    self.assertEqual(len(extracted.streams.audio), 1)
                    self.assertAlmostEqual(extracted.duration / av.time_base, 2.0, delta=0.1)
                    self.assertTrue(any(extracted.decode(audio=0)))
                return [TranscriptSegment(0.25, 1.5, "Hello!")], [], {"duration_seconds": 2.0}

            with (
                patch("desktop_app.CLOUD_ROOT", cloud),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", cloud_recordings),
                patch("desktop_app.transcribe", side_effect=recognize) as transcribe_mock,
            ):
                window.start_transcription()
                for _ in range(300):
                    if window.thread is None:
                        break
                    self.app.processEvents()
                    sleep(0.02)
                self.assertIsNone(window.thread)
                self.assertEqual(window._task_outcome, "complete", window.log_edit.toPlainText())
                transcribe_mock.assert_called_once()

                result_folder = output / "lesson"
                cloud_folder = cloud_recordings / "lesson"
                cloud_audio = cloud_folder / "lesson.m4a"
                self.assertEqual(source.read_bytes(), original_bytes)
                self.assertEqual((result_folder / "lesson.m4a").read_bytes(), cloud_audio.read_bytes())
                self.assertFalse(list(output.rglob("*.mp4")))
                self.assertFalse(list(cloud.rglob("*.mp4")))
                for path in (result_folder / "lesson.json", cloud_folder / "transcript.json"):
                    payload = json.loads(path.read_text())
                    self.assertEqual(payload["metadata"]["source"], str(cloud_audio))
                    self.assertEqual(payload["segments"][0]["start"], 0.25)
                record, = history.list_records()
                self.assertEqual(record.media_path, str(cloud_audio))
                window._open_history_record(record.id)
                local_audio = result_folder / "lesson.m4a"
                self.assertEqual(window.media_player.source().toLocalFile(), str(local_audio))
                for _ in range(100):
                    if window.media_player.isSeekable():
                        break
                    QTest.qWait(20)
                self.assertTrue(window.media_player.isSeekable())
                window.media_player.setPosition(250)
                self.assertEqual(window.media_player.position(), 250)
                window._prepare_retranscription(record.id)
                self.assertEqual(window.source_edit.text(), str(local_audio))
                self.assertTrue(window.keep_audio_only_check.isHidden())

    def test_cancel_configuration_returns_to_library(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window.cancel_setup_button.click()

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        self.assertEqual(window.source_edit.text(), "")

    def test_processing_stage_appears_beside_library(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window._update_execution_summary()
        window.show_history()
        window._set_details_visible(True)
        window._on_stage("正在识别语音…")

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        self.assertFalse(window.execution_page.isHidden())
        self.assertEqual(window.execution_title.text(), "正在识别语音")
        self.assertIn("●\u00a0识别", window.stage_timeline.text())
        self.assertIn("标准（small，推荐）", window.execution_config_summary.text())

    def test_cancelled_task_keeps_library_visible(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")
        window.show_history()
        window._set_details_visible(True)
        window._task_outcome = "cancelled"

        window._on_thread_finished()

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)

    def test_clearing_source_resets_previous_task_feedback(self):
        window = MainWindow()
        window.source_edit.setText("/tmp/example.mp3")
        window.drop_area.show_source("example.mp3", "音频文件")
        window.log_edit.setPlainText("旧的处理记录")
        window.status_label.setText("转写完成")
        window.last_output_dir = Path("/tmp/output")
        window.open_output_button.setVisible(True)

        window._clear_source()

        self.assertEqual(window.source_edit.text(), "")
        self.assertEqual(window.log_edit.toPlainText(), "")
        self.assertEqual(window.status_label.text(), "准备转写")
        self.assertIsNone(window.last_output_dir)
        self.assertTrue(window.open_output_button.isHidden())
        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        window.task_button.click()
        self.assertFalse(window.execution_page.isHidden())
        self.assertIs(window.task_pages.currentWidget(), window.empty_task_page)

    def test_pre_cancelled_worker_emits_cancelled(self):
        worker = TranscriptionWorker(
            source="/tmp/does-not-exist.mp3",
            model="base",
            language=None,
            output_dir=Path("/tmp/output"),
            dialogue=False,
            speakers=None,
        )
        cancelled = []
        failed = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.failed.connect(failed.append)

        worker.request_cancel()
        worker.run()

        self.assertEqual(cancelled, [True])
        self.assertEqual(failed, [])

    def test_result_reader_displays_timestamped_segments(self):
        window = MainWindow()
        segments = [
            {"start": 0.0, "end": 1.0, "text": "First segment."},
            {"start": 2.5, "end": 4.0, "text": "Second segment."},
        ]

        window._show_transcript_result("/tmp/example.mp3", segments)

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        self.assertEqual(window.transcript_list.count(), 2)
        self.assertIn("00:00:02", window.transcript_list.item(1).text())
        self.assertIn("Second segment.", window.transcript_list.item(1).text())

    def test_library_navigation_preserves_reader_and_source(self):
        window = MainWindow()
        window.source_edit.setText("/tmp/example.mp3")
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 0.0, "end": 1.0, "text": "First."}],
        )

        window.new_transcription_button.click()
        self.assertTrue(window.library.isVisibleTo(window))
        window.show_history()

        self.assertIs(window.page_stack.currentWidget(), window.reader_page)
        self.assertEqual(window.source_edit.text(), "/tmp/example.mp3")
        self.assertEqual(window.transcript_list.count(), 1)

    def test_library_toggle_preserves_search_reader_and_player(self):
        window = MainWindow()
        self.addCleanup(window.close)
        window.show()
        window._show_transcript_result(
            "/tmp/example.mp3", [{"start": 0.0, "end": 1.0, "text": "First."}],
        )
        window.library.search.setText("tea")
        self.app.processEvents()
        initial_width = window.reader_page.width()
        initial_library_width = window.library.width()
        source = window.media_player.source()
        window.library_toggle.click()
        self.assertFalse(window.library.isHidden())
        QTest.qWait(60)
        self.assertLess(window.library.width(), initial_library_width)
        QTest.qWait(180)
        self.assertTrue(window.library.isHidden())
        self.assertEqual(window.library_toggle.toolTip(), "展开转写记录")
        self.assertFalse(window.library_toggle.isChecked())
        self.assertGreater(window.reader_page.width(), initial_width)
        self.assertEqual(window.media_player.source(), source)
        self.assertEqual(window.transcript_list.count(), 1)
        window.library_toggle.click()
        QTest.qWait(240)
        self.assertFalse(window.library.isHidden())
        self.assertEqual(window.library.search.text(), "tea")
        self.assertEqual(window.library_toggle.toolTip(), "收起转写记录")
        self.assertTrue(window.library_toggle.isChecked())

    def test_player_stays_below_reader_with_task_sidebar_open(self):
        window = MainWindow()
        self.addCleanup(window.close)
        window.resize(900, 620)
        window.show()
        window.task_button.click()
        self.assertTrue(window.task_button.isChecked())
        self.assertTrue(window.empty_task_page.isVisibleTo(window))
        self.assertEqual(window.empty_task_page.text(), "暂无转写任务")
        player = window.findChild(QFrame, "playerPanel")
        for width in (900, 1440):
            window.resize(width, 620)
            QTest.qWait(120)
            self.assertIs(player.parentWidget(), window.page_stack.parentWidget())
            self.assertEqual(player.geometry().left(), window.page_stack.geometry().left())
            self.assertEqual(player.width(), window.page_stack.width())
            self.assertEqual(player.y(), window.page_stack.geometry().bottom() + 1)
            self.assertEqual(
                window.execution_page.x()
                - player.mapTo(window.task_splitter, player.rect().topRight()).x(),
                2,
            )
            self.assertEqual(
                player.mapTo(window.centralWidget(), player.rect().bottomLeft()).y(),
                window.centralWidget().rect().bottom(),
            )
            transport = (
                window.previous_sentence_button, window.play_button, window.next_sentence_button,
            )
            timeline = (window.current_time_label, window.player_slider, window.duration_label)
            options = (window.speed_combo, window.repeat_combo, window.playback_settings_button)
            if width == 900:
                self.assertLessEqual(player.height(), 70)
                self.assertLess(window.player_slider.geometry().bottom(), window.play_button.y())
                rows = (timeline, transport + options)
            else:
                self.assertLessEqual(player.height(), 44)
                rows = (timeline + transport + options,)
            for row in rows:
                for left, right in zip(row, row[1:]):
                    self.assertLess(left.geometry().right(), right.x())
                for control in row:
                    self.assertTrue(player.rect().contains(control.geometry()))
                    self.assertAlmostEqual(
                        control.geometry().center().y(), row[0].geometry().center().y(), delta=1,
                    )
            self.assertTrue(window.execution_page.isVisibleTo(window))
        window.task_button.click()
        QTest.qWait(20)
        self.assertFalse(window.task_button.isChecked())
        self.assertTrue(window.execution_page.isHidden())
        central = window.centralWidget()
        self.assertEqual(player.mapTo(central, player.rect().topRight()).x(), central.rect().right())
        edge = window.findChild(QFrame, "playerPanelEdge")
        divider = window.library_splitter
        self.assertEqual(edge.mapTo(divider, QPoint()).x(), divider.divider_position() + 1)
        self.assertEqual(edge.mapTo(central, edge.rect().topRight()).x() + 1, player.mapTo(central, QPoint()).x())
        self.assertEqual(edge.mapTo(central, edge.rect().bottomLeft()).y(), central.rect().bottom())
        self.assertEqual(edge.height(), player.height())

    def test_player_option_labels_fit_when_task_sidebar_is_open(self):
        window = MainWindow()
        self.addCleanup(window.close)
        window.resize(900, 620)
        window.show()
        window._set_details_visible(True)
        self.app.processEvents()
        for combo in (window.speed_combo, window.repeat_combo):
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            text_area = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo
            )
            required_width = max(
                combo.fontMetrics().horizontalAdvance(combo.itemText(index))
                for index in range(combo.count())
            )
            self.assertGreaterEqual(text_area.width(), required_width)
            arrow_area = combo.style().subControlRect(
                QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, combo
            )
            self.assertAlmostEqual(text_area.center().y(), arrow_area.center().y(), delta=1)
            combo.showPopup()
            self.app.processEvents()
            view = combo.view()
            try:
                self.assertTrue(view.isVisible())
                for row in range(combo.count()):
                    index = combo.model().index(row, 0)
                    self.assertGreaterEqual(view.viewport().width(), view.sizeHintForIndex(index).width())
                last = combo.model().index(combo.count() - 1, 0)
                QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(last).center())
                self.assertEqual(combo.currentIndex(), last.row())
            finally:
                combo.hidePopup()

    def test_reader_title_menu_opens_available_bbc_resources_and_finder(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        window.resize(900, 620)
        window.show()
        window._set_details_visible(True)
        resources = {
            "worksheet_url": "https://www.bbc.co.uk/learningenglish/worksheet.pdf",
            "transcript_url": "https://www.bbc.co.uk/learningenglish/transcript.pdf",
            "url": "https://www.bbc.co.uk/learningenglish/episode",
            "video_url": "https://example.com/unavailable",
        }
        items = [{"start": 0.0, "end": 1.0, "text": "First."}]
        window._show_record_preview(root / "first.json", str(root / "first.mp3"), items, {"bbc_episode": resources})
        self.app.processEvents()
        self.assertTrue(window.reader_title.isVisibleTo(window))
        menu = window.reader_title.menu()
        actions = [action for action in menu.actions() if action.isVisible() and not action.isSeparator()]
        self.assertEqual([action.text() for action in actions], [
            "BBC 练习题", "英文原稿", "BBC 单集页面", "在 Finder 中显示",
        ])
        with patch("desktop_app.QDesktopServices.openUrl") as open_url:
            for action in actions:
                action.trigger()
            self.assertEqual([call.args[0] for call in open_url.call_args_list], [
                QUrl(resources[key]) for key in ("worksheet_url", "transcript_url", "url")
            ] + [QUrl.fromLocalFile(str(root))])

        window._show_record_preview(root / "second.json", str(root / "second.mp3"), items, {})
        self.assertEqual([action.text() for action in menu.actions() if action.isVisible()], ["在 Finder 中显示"])

    def test_mac_translation_streams_by_segment_and_reopens_cached_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "translation-helper"
            helper.write_text(f"""#!{sys.executable}
import json
import sys

job = json.load(sys.stdin)
assert job["sourceLanguage"] == "en"
assert [segment["index"] for segment in job["segments"]] == [1]
print(json.dumps({{"translations": {{"1": "第二段", "0": "不应覆盖", "9": "无效段落"}}}}), flush=True)
print(json.dumps({{"done": True}}), flush=True)
""", encoding="utf-8")
            helper.chmod(0o755)
            original = [
                {"start": 0.0, "end": 1.0, "text": "First", "translation": "已有第一段译文"},
                {"start": 1.0, "end": 2.0, "text": "Second"},
            ]
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            with (
                patch("desktop_app.mac_translation_supported", return_value=True),
                patch.dict(os.environ, {"SHENGJI_TRANSLATION_HELPER": str(helper)}),
            ):
                window._show_transcript_result(
                    str(root / "audio.mp3"), [item.copy() for item in original],
                    record_key="first.json", source_language="en",
                )
                window.translation_button.click()
                self.assertEqual(window.translation_button.text(), "取消翻译")
                window._show_transcript_result(
                    str(root / "other.mp3"), [{"start": 0.0, "end": 1.0, "text": "Other"}],
                    record_key="other.json",
                )
                self.assertFalse(window.translation_button.isEnabled())
                for _ in range(100):
                    if window._translation_path is None:
                        break
                    QTest.qWait(20)
                self.assertIsNone(window._translation_path)
                self.assertNotIn("第二段", window.transcript_list.item(0).text())
                self.assertEqual(window.media_player.source().toLocalFile(), str(root / "audio.mp3"))
                window._show_transcript_result(
                    str(root / "audio.mp3"), original, record_key="first.json", source_language="en",
                )
                self.assertIn("已有第一段译文", window.transcript_list.item(0).text())
                self.assertIn("第二段", window.transcript_list.item(1).text())
                self.assertTrue(window.translation_button.isHidden())

    def test_mac_merges_cloud_translations_with_local_cache_for_matching_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cloud_root = root / "Cloud"
            grouped = cloud_root / "转写资料"
            cloud_folder = grouped / "英语" / "BBC" / "BBC-6ME-261126"
            cloud_folder.mkdir(parents=True)
            result = root / "Local" / cloud_folder.name / "transcript.json"
            result.parent.mkdir(parents=True)
            media = result.with_suffix(".mp3")
            media.touch()
            segments = [{"start": 0, "end": 1, "text": "First"}, {"start": 1, "end": 2, "text": "Second"}]
            result.write_text(json.dumps({"metadata": {"source": str(media)}, "segments": segments}), encoding="utf-8")
            cloud_json = cloud_folder / "transcript.json"
            data = json.dumps({"metadata": {"source": "audio.mp3"}, "segments": segments}).encode()
            cloud_json.write_bytes(data)
            (cloud_folder / "audio.mp3").touch()
            shared = cloud_folder / "译文" / sha256(data).hexdigest()
            shared.mkdir(parents=True)
            (shared / "00000000-0000-4000-8000-000000000001.zh-Hans.json").write_text(
                json.dumps({"0": "手机译文", "99": "无效段落"}), encoding="utf-8"
            )
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(self.close_cloud_reader, window)
            items, _ = window._parse_transcript_payload({"segments": segments})
            cache = window.translation_cache
            cache.write(cache.path_for(items), {"1": "Mac 译文"})
            with (
                patch("desktop_app.CLOUD_ROOT", cloud_root),
                patch("desktop_app.CLOUD_RECORDINGS_DIR", grouped),
            ):
                self.assertTrue(window._open_existing_result_path(result))
                for _ in range(100):
                    if not window._cloud_translation_running:
                        break
                    QTest.qWait(20)
                self.assertFalse(window._cloud_translation_running)
            self.assertIn("手机译文", window.transcript_list.item(0).text())
            self.assertIn("Mac 译文", window.transcript_list.item(1).text())
            self.assertEqual(cache.read(cache.path_for(items)), {"0": "手机译文", "1": "Mac 译文"})
            own = shared / f"{cache.device_id()}.zh-Hans.json"
            self.assertEqual(json.loads(own.read_text()), {"1": "Mac 译文"})

            # A copy with changed segments must not be paired with the open local transcript.
            cloud_json.write_text(json.dumps({"segments": [segments[1], segments[0]]}), encoding="utf-8")
            self.assertEqual(window.cloud_translation._synchronize(
                result, cache.path_for(items), cache, cloud_root, grouped, window._parse_transcript_payload
            ), {})

    def test_playback_position_highlights_current_segment(self):
        window = MainWindow()
        window._show_transcript_result(
            "/tmp/example.mp3",
            [
                {"start": 0.0, "end": 1.0, "text": "First."},
                {"start": 1.2, "end": 2.0, "text": "Second."},
            ],
        )

        window._on_player_position_changed(1100)
        self.assertEqual(window.transcript_list.currentRow(), -1)
        window._on_player_position_changed(1300)

        self.assertEqual(window.transcript_list.currentRow(), 1)
        self.assertEqual(window.current_time_label.text(), "00:01")

    def test_transcript_segments_do_not_show_hover_tooltips(self):
        window = MainWindow()
        self.addCleanup(window.close)
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 0.0, "end": 1.0, "text": "First."}],
        )

        self.assertEqual(window.transcript_list.item(0).toolTip(), "")

    def test_clicking_transcript_seeks_and_plays(self):
        class FakePlayer:
            def __init__(self):
                self.position = None
                self.played = False

            def setPosition(self, position):
                self.position = position

            def isSeekable(self):
                return True

            def duration(self):
                return 5000

            def mediaStatus(self):
                return QMediaPlayer.MediaStatus.LoadedMedia

            def playbackState(self):
                return QMediaPlayer.PlaybackState.StoppedState

            def play(self):
                self.played = True

        window = MainWindow()
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 3.25, "end": 5.0, "text": "Target."}],
        )
        fake_player = FakePlayer()
        window.media_player = fake_player

        window._on_transcript_item_clicked(window.transcript_list.item(0))

        self.assertEqual(fake_player.position, 3250)
        self.assertTrue(fake_player.played)

    def test_sentence_buttons_step_from_the_playhead_or_pending_seek(self):
        window = MainWindow()
        self.addCleanup(window.close)
        self.assertFalse(window.next_sentence_button.isEnabled())
        window._show_transcript_result(
            "/tmp/example.mp3",
            [
                {"start": 0.0, "end": 1.0, "text": "First."},
                {"start": 1.2, "end": 2.0, "text": "Second."},
                {"start": 2.5, "end": 3.0, "text": "Third."},
            ],
        )
        with (
            patch.object(window.media_player, "position", return_value=500),
            patch.object(window, "_apply_pending_seek"),
        ):
            window.previous_sentence_button.click()
            self.assertIsNone(window._pending_seek_position)
            for button, position, row in (
                (window.next_sentence_button, 1200, 1),
                (window.next_sentence_button, 2500, 2),
                (window.next_sentence_button, 2500, 2),
                (window.previous_sentence_button, 1200, 1),
                (window.previous_sentence_button, 0, 0),
            ):
                with self.subTest(position=position):
                    button.click()
                    self.assertEqual(window._pending_seek_position, position)
                    self.assertEqual(window.transcript_list.currentRow(), row)
                    self.assertEqual(window._repeat_segment_row, row)
                    self.assertTrue(window._play_after_pending_seek)
            window._pending_seek_position = None

    def test_clicking_a_wrapped_word_restarts_at_its_timestamp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        original = "We waited a long time. " * 12 + "Finally."
        items, _ = window._parse_transcript_payload({"segments": [{
            "start": 2, "end": 20, "speaker": "🎙",
            "text": original,
            "words": [{"offset": len(original) - 8, "length": 8, "start": 17, "end": 18}],
            "translation": "最后。",
        }]})
        window._show_transcript_result("/tmp/example.mp3", items)
        window.resize(850, 700)
        window.show()
        QApplication.processEvents()
        view = window.transcript_list
        item = view.item(0)
        row_rect = view.visualItemRect(item)
        delegate = view.itemDelegate()
        document = delegate.document(item.text(), row_rect.width())
        document.documentLayout()
        block = document.begin()
        index = view._text_start(item) + items[0]["words"][0]["offset"]
        line = block.layout().lineForTextPosition(index)
        self.assertGreater(line.lineNumber(), 0)
        left, _ = line.cursorToX(index)
        right, _ = line.cursorToX(index + 1)
        word = row_rect.topLeft() + QPoint(
            delegate.horizontal_padding + round(left + 0.75 * (right - left)),
            delegate.vertical_padding + round(line.y() + line.height() / 2),
        )
        timestamp = row_rect.topLeft() + QPoint(delegate.horizontal_padding + 3, delegate.vertical_padding + 7)
        with patch.object(window, "_play_transcript_position") as play:
            for point in (word, word, timestamp):
                QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual([call.args for call in play.call_args_list], [(17000, 0), (17000, 0), (2000, 0)])
            self.assertTrue(play.call_args_list[0].kwargs["repeat_from_position"])

            play.reset_mock()
            window.play_from_word_action.trigger()
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=word)
            play.assert_called_once_with(2000, 0)
            self.assertFalse(settings.value("playFromClickedWord", True, type=bool))

    def test_clicking_a_mark_uses_the_player_word_setting(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        window._show_transcript_result(str(root / "audio.wav"), [{
            "start": 2, "end": 6, "text": "first, next", "translation": "第一，下一",
            "words": [{"offset": 7, "length": 4, "start": 4.5, "end": 5}],
        }])
        self.assertTrue(window.reader_description.isHidden())
        self.assertIn(window.play_from_word_action, window.playback_settings_button.menu().actions())

        window._add_transcript_mark([{"time": 2000, "start": 5, "text": ", next", "type": "original"}])
        window._add_transcript_mark([{"time": 2000, "start": 3, "text": "下一", "type": "translation"}])
        original, translation = (window.marks_list.item(i) for i in range(2))
        with patch.object(window, "_play_transcript_position") as play:
            window.marks_list.itemClicked.emit(original)
            play.assert_called_once_with(4500, 0, repeat_from_position=True)
            play.reset_mock()
            window.marks_list.itemClicked.emit(translation)
            play.assert_called_once_with(2000, 0)
            play.reset_mock()
            window.playback_settings_button.menu().actions()[0].trigger()
            window.marks_list.itemClicked.emit(original)
            play.assert_called_once_with(2000, 0)

    def test_transcript_clicks_stay_in_place_and_follow_pauses_when_scrolled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "audio.wav"
            with wave.open(str(audio), "wb") as stream:
                stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                stream.writeframes(bytes(50 * 8000 * 2))
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
            try:
                window.resize(1000, 780)
                window._show_transcript_result(str(audio), [
                    {"start": row, "end": row + 1, "text": f"Sentence {row}."}
                    for row in range(50)
                ])
                window.show()
                self.app.processEvents()
                view = window.transcript_list
                scrollbar = view.verticalScrollBar()
                viewport = view.viewport()
                scrollbar.setValue(view.visualItemRect(view.item(8)).top())
                initial_scroll = scrollbar.value()
                self.assertGreater(initial_scroll, 0)
                position = 0

                def seek(value):
                    nonlocal position
                    position = value
                    window._on_player_position_changed(value)

                with (
                    patch.object(window.media_player, "mediaStatus", return_value=QMediaPlayer.MediaStatus.LoadedMedia),
                    patch.object(window.media_player, "isSeekable", return_value=True),
                    patch.object(
                        window.media_player, "playbackState", return_value=QMediaPlayer.PlaybackState.PlayingState,
                    ) as playback_state,
                    patch.object(window.media_player, "position", side_effect=lambda: position),
                    patch.object(window.media_player, "setPosition", side_effect=seek),
                    patch.object(window.media_player, "play") as play,
                ):
                    for row in (9, 10, 11):
                        rect = view.visualItemRect(view.item(row))
                        self.assertTrue(viewport.rect().contains(rect))
                        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=rect.center())
                        self.assertEqual(position, row * 1000)
                        self.assertEqual(view.currentRow(), row)
                        self.assertEqual(scrollbar.value(), initial_scroll)
                    self.assertEqual(play.call_count, 3)

                    seek(12000)
                    self.assertEqual(view.currentRow(), 12)
                    self.assertEqual(scrollbar.value(), initial_scroll)

                    point = viewport.rect().center()

                    def scroll(delta, phase=Qt.ScrollPhase.NoScrollPhase):
                        event = QWheelEvent(
                            QPointF(point), QPointF(viewport.mapToGlobal(point)),
                            QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, phase, False,
                        )
                        QCoreApplication.sendEvent(viewport, event)

                    timer = window._transcript_follow_timer
                    self.assertEqual(timer.interval(), 5000)
                    scroll(-360)
                    manually_scrolled = scrollbar.value()
                    self.assertGreater(manually_scrolled, initial_scroll)
                    seek(1000)
                    self.assertEqual(view.currentRow(), 1)
                    self.assertEqual(scrollbar.value(), manually_scrolled)
                    self.assertTrue(window.return_to_playback_button.isVisible())
                    self.assertTrue(timer.isActive())

                    QTest.mouseClick(window.return_to_playback_button, Qt.MouseButton.LeftButton)
                    self.assertEqual(position, 1000)
                    self.assertTrue(viewport.rect().contains(view.visualItemRect(view.currentItem())))
                    self.assertFalse(window.return_to_playback_button.isVisible())
                    self.assertFalse(timer.isActive())
                    seek(40000)
                    self.assertTrue(viewport.rect().contains(view.visualItemRect(view.currentItem())))
                    self.assertTrue(view.visualItemRect(view.currentItem()).contains(viewport.rect().center()))

                    timer.setInterval(120)
                    scroll(0, Qt.ScrollPhase.ScrollBegin)
                    scroll(-240, Qt.ScrollPhase.ScrollUpdate)
                    scroll(-120, Qt.ScrollPhase.ScrollMomentum)
                    seek(24000)
                    self.assertTrue(window.return_to_playback_button.isVisible())
                    self.assertFalse(timer.isActive())
                    scroll(0, Qt.ScrollPhase.ScrollEnd)
                    self.assertTrue(timer.isActive())
                    QTest.qWait(400)
                    self.assertEqual(view.currentRow(), 24)
                    self.assertTrue(view.visualItemRect(view.currentItem()).contains(viewport.rect().center()))
                    self.assertFalse(window.return_to_playback_button.isVisible())
                    for row in (25, 26):
                        self.assertTrue(viewport.rect().contains(view.visualItemRect(view.item(row))))
                        seek(row * 1000)
                        self.assertEqual(view.visualItemRect(view.currentItem()).center().y(), point.y())

                    scroll(-360)
                    lower_point = QPoint(point.x(), viewport.height() * 3 // 4)
                    lower_row = view.indexAt(lower_point).row()
                    seek(lower_row * 1000)
                    self.assertTrue(viewport.rect().contains(view.visualItemRect(view.currentItem())))
                    self.assertGreater(view.visualItemRect(view.currentItem()).top(), point.y())
                    QTest.qWait(400)
                    self.assertTrue(view.visualItemRect(view.currentItem()).contains(point))

                    scroll(360)
                    visible_row = view.indexAt(viewport.rect().center()).row()
                    seek(visible_row * 1000)
                    self.assertTrue(timer.isActive())
                    QTest.qWait(400)
                    self.assertTrue(window._transcript_following)
                    self.assertEqual(view.visualItemRect(view.currentItem()).center().y(), point.y())

                    scroll(-360)
                    seek(1000)
                    playback_state.return_value = QMediaPlayer.PlaybackState.PausedState
                    window._on_playback_state_changed(playback_state.return_value)
                    QTest.qWait(160)
                    self.assertTrue(window.return_to_playback_button.isVisible())
                    self.assertEqual(view.currentRow(), 1)
                    self.assertFalse(timer.isActive())
            finally:
                window.close()

    def test_learning_status_syncs_for_unopened_material_and_can_be_cleared(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = self.cloud_recordings / "英语" / "lesson"
        folder.mkdir(parents=True)
        result = folder / "transcript.json"
        result.write_text(json.dumps([{"start": 0, "end": 1, "text": "First"}]))
        media = folder / "audio.wav"
        with wave.open(str(media), "wb") as audio:
            audio.setparams((1, 2, 8_000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\0" * 16_000)
        store = HistoryStore(root / "history.json")
        record = store.upsert(title="Lesson", result_path=result, media_path=media)
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        phone = "00000000-0000-4000-8000-000000000001"
        tablet = "00000000-0000-4000-8000-000000000002"
        review = StatusEntry.change("review", phone, None)
        synchronize_learning_status(folder, phone, review)
        window = MainWindow(store, settings=settings)
        self.addCleanup(self.close_cloud_reader, window)

        def finish_sync():
            for _ in range(100):
                if not window._learning_sync_running:
                    return
                QTest.qWait(20)
            self.fail("Learning status sync did not finish")

        finish_sync()
        self.assertIsNone(window._preview_key)
        window.library.review_filter.setChecked(True)
        self.assertEqual(window.library.record_list.count(), 1)
        row = window.library.record_list.item(0)
        self.assertEqual(row.data(Qt.ItemDataRole.UserRole), record.id)
        self.assertEqual(row.data(HistoryRowDelegate.learning_status_role), "review")
        self.assertIn("待复习", row.data(Qt.ItemDataRole.AccessibleTextRole))

        window._open_history_record(record.id)
        self.assertTrue(window.learning_status_actions["review"].isChecked())
        window.learning_status_actions["mastered"].trigger()
        finish_sync()
        self.assertIn("已掌握", window.learning_status_button.text())
        self.assertIsNone(window.library.record_list.item(0).data(Qt.ItemDataRole.UserRole))
        mastered = synchronize_learning_status(folder, tablet, None)
        self.assertEqual(mastered.status, "mastered")

        reset = StatusEntry.change("unmarked", tablet, mastered)
        synchronize_learning_status(folder, tablet, reset)
        window._sync_learning_statuses()
        finish_sync()
        self.assertTrue(window.learning_status_actions["unmarked"].isChecked())
        self.assertEqual(synchronize_learning_status(folder, phone, review), reset)
        self.assertEqual(StatusEntry.from_data(json.loads(settings.value(f"learningStatus/{record.id}"))), reset)

    def test_cloud_marks_update_open_mac_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            grouped = root / "转写资料"
            folder = grouped / "lesson"
            folder.mkdir(parents=True)
            result = folder / "transcript.json"
            segments = [{"start": 0.0, "end": 1.0, "text": "First", "translation": "第一句"}]
            data = json.dumps(segments).encode()
            result.write_bytes(data)
            shared = folder / "标记" / sha256(data).hexdigest()
            shared.mkdir(parents=True)
            phone = shared / "00000000-0000-4000-8000-000000000001.json"
            part = dict(time=0, type="translation", start=1, text="一句")
            phone.write_text(json.dumps(dict(version=1, marks={"phone": [part]}, deleted=[])))
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
            with patch("desktop_app.CLOUD_ROOT", root), patch("desktop_app.CLOUD_RECORDINGS_DIR", grouped):
                window._show_transcript_result("test", segments, record_key=str(result), cloud_record=result)
                for _ in range(100):
                    if window.marks_list.count():
                        break
                    QTest.qWait(20)
                self.assertEqual(window._transcript_marks, [[part]])
                self.assertEqual(window.transcript_list.marked_ranges[0], [(19, 21)])
                phone.write_text(json.dumps(dict(version=1, marks={}, deleted=["phone"])))
                window._sync_marks()
                for _ in range(100):
                    if not window.marks_list.count():
                        break
                    QTest.qWait(20)
                self.assertEqual(window._transcript_marks, [])
                self.assertFalse(window.transcript_list.marked_ranges)

    def test_listening_mark_tag_counts_unopened_cloud_records_and_updates_on_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = self.cloud_recordings / "lesson"
            folder.mkdir(parents=True)
            result = folder / "transcript.json"
            data = json.dumps([
                {"start": 0, "end": 1, "text": "First"},
                {"start": 1, "end": 2, "text": "Second"},
            ]).encode()
            result.write_bytes(data)
            media = folder / "audio.wav"
            media.touch()
            shared = folder / "标记" / sha256(data).hexdigest()
            shared.mkdir(parents=True)
            phone = shared / "00000000-0000-4000-8000-000000000001.json"
            first = dict(time=0, type="original", start=0, text="First")
            second = dict(time=1000, type="original", start=0, text="Second")
            marks = {"mark": [first, second], "duplicate": [first, second], "removed": [second]}
            phone.write_text(json.dumps(dict(version=1, marks=marks, deleted=[])))
            store = HistoryStore(root / "history.json")
            record = store.upsert(title="Lesson", result_path=result, media_path=media)
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(store, settings=settings)
            self.addCleanup(self.close_cloud_reader, window)

            def tag():
                view = window.library.record_list
                row = next(view.item(i) for i in range(view.count())
                           if view.item(i).data(Qt.ItemDataRole.UserRole) == record.id)
                return row.data(HistoryRowDelegate.mark_count_role)

            self.assertIsNone(window._preview_key)
            for _ in range(100):
                if tag() is not None:
                    break
                QTest.qWait(20)
            self.assertEqual(tag(), 2)
            self.assertEqual(list(shared.iterdir()), [phone])

            phone.write_text(json.dumps(dict(version=1, marks=marks, deleted=["removed"])))
            window._open_history_record(record.id)
            for _ in range(100):
                if window.marks_list.count():
                    break
                QTest.qWait(20)
            self.assertEqual(window.marks_list.count(), 1)
            self.assertEqual(tag(), 1)

            window._transcript_marks.clear()
            window._save_transcript_marks()
            self.assertIsNone(tag())
            window._add_transcript_mark([first])
            self.assertEqual(tag(), 1)

    def test_mark_migration_splits_bilingual_selection_and_preserves_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            window = MainWindow(HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.settings = QSettings(str(root / "test.ini"), QSettings.Format.IniFormat)
            window._preview_key = "legacy"
            key = window._marks_setting()
            legacy = [[{"time": 0, "start": 15, "text": "listen\n练习"}]]
            window.settings.setValue(key, legacy)
            segments = [{"start": 0, "end": 1, "text": "🎧 listen", "translation": "练习听力"}]
            window._show_transcript_result("test", segments, record_key="legacy")
            self.assertEqual(window._transcript_marks, [[
                dict(time=0, type="original", start=3, text="listen"),
                dict(time=0, type="translation", start=0, text="练习"),
            ]])
            self.assertEqual(window.transcript_list.marked_ranges[0], [(15, 21), (22, 24)])
            window._transcript_marks.clear()
            window._save_transcript_marks()
            window._show_transcript_result("test", segments, record_key="legacy")
            self.assertEqual(window._transcript_marks, [])
            self.assertEqual(window.settings.value(key, [], type=list), legacy)

    def test_all_listening_favorites_opens_the_saved_subtitle_in_each_record(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        history = HistoryStore(root / "history.json")
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(history, settings=settings)
        self.addCleanup(window.close)
        window.show()
        records = []
        for name, row in (("First lesson", 58), ("Second lesson", 54)):
            audio = root / f"{name}.wav"
            audio.touch()
            result = root / f"{name}.json"
            segments = [{"start": index, "end": index + 1, "text": f"{name}, line {index}."}
                        for index in range(60)]
            result.write_text(json.dumps({"segments": segments, "metadata": {"source": str(audio)}}))
            history.upsert(title=name, result_path=result, media_path=audio)
            window.listening_favorite_store.save(str(result), [
                dict(time=row * 1000, type="original", start=0, text=name),
            ])
            records.append((result, row))
        window._refresh_library()

        with patch.object(window, "_load_preview_audio"), patch.object(window, "_play_preview") as play:
            for index in (0, 1, 1):
                result, row = records[-1 - index]
                window.library.all_favorites_button.click()
                self.assertIs(window.page_stack.currentWidget(), window.all_favorites_page)
                self.assertEqual(window.all_favorites_list.count(), 2)
                item = window.all_favorites_list.item(index)
                self.assertTrue(item.text().startswith(f"{result.stem} · "))
                window.all_favorites_list.itemClicked.emit(item)
                self.app.processEvents()
                self.assertEqual(window._preview_key, str(result))
                self.assertIs(window.page_stack.currentWidget(), window.reader_page)
                self.assertTrue(window.transcript_list.playback_row_is_visible(row))
                self.assertIn(row, window.transcript_list.favorite_ranges)
            play.assert_not_called()

    def test_dragging_subtitles_marks_text_without_clicking_and_restores_per_record(self):
        segments = [
            {"start": 0.0, "end": 1.0, "text": "Mark this phrase."},
            {"start": 1.0, "end": 2.0, "text": "Second subtitle."},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings_path = str(root / "settings.ini")
            window = MainWindow(history_store=HistoryStore(root / "history.json"))
            self.addCleanup(window.close)
            window.settings = QSettings(settings_path, QSettings.Format.IniFormat)
            window._show_transcript_result(str(root / "audio.wav"), segments, record_key="one")
            window.show()
            self.app.processEvents()
            view = window.transcript_list
            item = view.item(0)
            rect = view.visualItemRect(item)
            delegate = view.itemDelegate()
            document = delegate.document(item.text(), rect.width())
            document.size()
            block = document.begin()
            layout = block.layout()
            self.assertGreater(layout.lineCount(), 0)
            line = layout.lineAt(0)
            start = item.text().index("this")
            end = start + len("this phrase")

            def at_offset(offset):
                return QPoint(
                    rect.x() + delegate.horizontal_padding + round(line.cursorToX(offset)[0]),
                    rect.y() + delegate.vertical_padding + round(line.height() / 2),
                )

            window._highlight_transcript_row(0)
            with (
                patch.object(window, "_toggle_playback") as toggle,
                patch.object(
                    window.media_player, "playbackState", return_value=QMediaPlayer.PlaybackState.PlayingState,
                ),
            ):
                QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(start))
                toggle.assert_called_once()
                toggle.reset_mock()
                QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(start))
                QTest.mouseMove(view.viewport(), at_offset(end))
                window._highlight_transcript_row(1)
                self.assertEqual(view.currentRow(), 0)
                QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(end))
                self.assertEqual(view.selection, {0: (start, end)})
                self.assertFalse(window._transcript_follow_timer.isActive())
                window._highlight_transcript_row(1)
                self.assertEqual(view.currentRow(), 0)
                view._menu.actions()[0].trigger()
                toggle.assert_not_called()
                self.assertTrue(window._transcript_follow_timer.isActive())
            self.assertFalse(view.holding_selection)
            self.assertEqual(view.marked_ranges[0], [(start, end)])
            self.assertEqual(window.marks_list.item(0).text(), "00:00:00\nthis phrase")

            window.settings = QSettings(settings_path, QSettings.Format.IniFormat)
            window._show_transcript_result(str(root / "audio.wav"), segments, record_key="two")
            self.assertEqual(window.marks_list.count(), 0)
            window._show_transcript_result(str(root / "audio.wav"), segments, record_key="one")
            self.assertEqual(window.marks_list.count(), 1)
            self.assertEqual(view.marked_ranges[0], [(start, end)])
            with patch.object(window, "_play_transcript_position") as play:
                window.marks_list.itemClicked.emit(window.marks_list.item(0))
                play.assert_called_once_with(0, 0)

            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(start))
            QTest.mouseMove(view.viewport(), at_offset(end))
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(end))
            view._menu.hide()
            self.app.processEvents()
            self.assertFalse(view.holding_selection)
            self.assertEqual(window.marks_list.count(), 1)

            QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(start))
            QTest.mouseMove(view.viewport(), at_offset(end))
            QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=at_offset(end))
            lookup = next(action for action in view._menu.actions() if action.text() == "查词")
            with patch("desktop_vocabulary.WordDetail.play_pronunciations", autospec=True):
                QTest.mouseClick(
                    view._menu, Qt.MouseButton.LeftButton, pos=view._menu.actionGeometry(lookup).center(),
                )
            dialog = window.reader_word_dialog
            self.assertIsNotNone(dialog)
            self.assertTrue(dialog.isVisible())
            self.assertEqual(dialog.detail.current_request.word, "this phrase")
            self.assertEqual(dialog.detail.current_request.sentence, "Mark this phrase.")
            self.assertFalse(view.holding_selection)
            self.assertEqual(window.marks_list.count(), 1)
            window._workspace_stack.setCurrentWidget(window.vocabulary_workspace)
            self.assertFalse(dialog.isVisible())

    def test_contained_transcript_marks_are_kept_as_one_mark(self):
        class MarkOwner:
            _transcript_mark_contains = staticmethod(MainWindow._transcript_mark_contains)

            def __init__(self):
                self._transcript_marks = []
                self.saved = 0

            def _save_transcript_marks(self):
                self.saved += 1

        window = MarkOwner()
        outer = [{"time": 0, "start": 12, "text": "this phrase"}]
        inner = [{"time": 0, "start": 17, "text": "phrase"}]

        MainWindow._add_transcript_mark(window, outer)
        MainWindow._add_transcript_mark(window, inner)

        self.assertEqual(window._transcript_marks, [outer])
        self.assertEqual(window.saved, 1)

    def test_larger_transcript_mark_replaces_a_contained_mark(self):
        class MarkOwner:
            _transcript_mark_contains = staticmethod(MainWindow._transcript_mark_contains)

            def __init__(self):
                self._transcript_marks = []
                self.saved = 0

            def _save_transcript_marks(self):
                self.saved += 1

        window = MarkOwner()
        inner = [{"time": 0, "start": 17, "text": "phrase"}]
        outer = [{"time": 0, "start": 12, "text": "this phrase"}]

        MainWindow._add_transcript_mark(window, inner)
        MainWindow._add_transcript_mark(window, outer)

        self.assertEqual(window._transcript_marks, [outer])
        self.assertEqual(window.saved, 2)

    def test_scrollbar_dimensions_are_shared_across_workspaces(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        notes = window._notes_workspace
        if notes is None:
            notes = NotesWorkspace(root)
            window._workspace_stack.addWidget(notes)
            self.addCleanup(notes.mac_translation.close)
        catalog = BbcCatalogDialog(window, lambda _: False)
        self.addCleanup(catalog.close)

        for view in (
            window.library.record_list, window.transcript_list, window.marks_list,
            notes.list, notes.preview, notes.contents_tree, notes.excerpts_list,
            window.vocabulary_workspace.words, window.vocabulary_workspace.chapter_tree,
            window.dictionary_workspace.results, window.task_queue, window.log_edit, catalog.list,
        ):
            with self.subTest(view=view.objectName() or view.accessibleName()):
                vertical = view.verticalScrollBar()
                horizontal = view.horizontalScrollBar()
                vertical.ensurePolished()
                horizontal.ensurePolished()
                self.assertEqual(vertical.sizeHint().width(), 8)
                self.assertEqual(horizontal.sizeHint().height(), 8)

    def test_detail_scroll_areas_reach_the_window_edge(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        notes = window._notes_workspace
        if notes is None:
            notes = window._notes_workspace = NotesWorkspace(root)
            index = window._workspace_stack.addWidget(notes)
            button = QPushButton(window)
            button.setCheckable(True)
            button.hide()
            window._workspace_buttons.addButton(button, index)
        window.show()

        for workspace in (window.vocabulary_workspace, window.dictionary_workspace):
            with self.subTest(workspace=type(workspace).__name__):
                window._workspace_stack.setCurrentWidget(workspace)
                self.app.processEvents()
                body = workspace.detail.body
                self.assertEqual(body.mapTo(window, QPoint(body.width(), 0)).x(), window.width())
                self.assertGreater(workspace.detail.detail_layout.contentsMargins().right(), 0)

        window._workspace_stack.setCurrentWidget(notes)
        notes.root.mkdir(parents=True, exist_ok=True)
        (notes.root / "sample.md").write_text("\n\n".join(f"Line {row}" for row in range(150)))
        notes.refresh()
        notes.list.setCurrentRow(0)
        self.app.processEvents()
        bar = notes.preview.verticalScrollBar()
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.mapTo(window, QPoint(bar.width(), 0)).x(), window.width())
        self.assertLess(notes.more_button.mapTo(window, QPoint(notes.more_button.width(), 0)).x(),
                        window.width())

        dialog = WordDetailDialog(window.vocabulary_context, window)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        body = dialog.detail.body
        self.assertEqual(body.mapTo(dialog, QPoint(body.width(), 0)).x(), dialog.width())

    def test_sidebar_scrollbars_match_the_listening_divider_gap(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        store = HistoryStore(root / "fixtures.json")
        for row in range(60):
            store.upsert(title=f"Record {row}", result_path=root / f"{row}.json",
                         media_path=root / f"{row}.mp3")
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        window.show()
        self.app.processEvents()
        window.library.set_records(store.list_records())
        self.app.processEvents()

        def divider_gap(splitter, view):
            bar = view.verticalScrollBar()
            self.assertTrue(bar.isVisible())
            self.assertGreater(bar.maximum(), 0)
            return splitter.divider_position() - bar.mapTo(splitter, QPoint(bar.width(), 0)).x()

        expected_gap = divider_gap(window.library_splitter, window.library.record_list)
        vocabulary = window.vocabulary_workspace
        dictionary = window.dictionary_workspace
        notes = window._notes_workspace
        if notes is None:
            notes = NotesWorkspace(root)
            notes.setStyleSheet(window.styleSheet())
            notes.resize(window.size())
            self.addCleanup(notes.mac_translation.close)
            self.addCleanup(notes.close)

        for splitter, view, search in (
            (vocabulary, vocabulary.words, vocabulary.search),
            (vocabulary, vocabulary.chapter_tree, vocabulary.search),
            (dictionary, dictionary.results, dictionary.search),
            (notes, notes.list, notes.search),
        ):
            with self.subTest(workspace=type(splitter).__name__, view=view.objectName()):
                if splitter is notes and window._notes_workspace is None:
                    notes.show()
                else:
                    window._workspace_stack.setCurrentWidget(splitter)
                if splitter is vocabulary:
                    vocabulary.words.setVisible(view is vocabulary.words)
                    vocabulary.chapter_tree.setVisible(view is vocabulary.chapter_tree)
                if view in (vocabulary.chapter_tree, notes.list):
                    view.addTopLevelItems([QTreeWidgetItem([f"Row {row}"]) for row in range(80)])
                else:
                    view.addItems([f"Row {row}" for row in range(80)])
                for sidebar_width in (260, 310):
                    splitter.setSizes([sidebar_width, splitter.width() - sidebar_width])
                    self.app.processEvents()
                    self.assertEqual(divider_gap(splitter, view), expected_gap)
                    self.assertEqual(view.viewport().mapTo(splitter, QPoint()).x(),
                                     search.mapTo(splitter, QPoint()).x())
                    bar = view.verticalScrollBar()
                    viewport = view.viewport()
                    viewport_right = viewport.mapTo(splitter, QPoint(viewport.width(), 0)).x()
                    self.assertEqual(
                        bar.mapTo(splitter, QPoint()).x() - viewport_right,
                        SIDEBAR_LAYOUT_MARGINS[2],
                    )

        contents = notes.contents_tree
        contents.addTopLevelItems([QTreeWidgetItem([f"Chapter {row}"]) for row in range(80)])
        contents.show()
        self.app.processEvents()
        self.assertEqual(divider_gap(contents.parentWidget(), contents), expected_gap)

    def test_listening_scroll_edges_appear_without_moving_content(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        store = HistoryStore(root / "history.json")
        for row in range(40):
            store.upsert(title=f"Record {row}", result_path=root / f"{row}.json",
                         media_path=root / f"{row}.mp3")
        window = MainWindow(store, settings=settings)
        self.addCleanup(window.close)
        window.show()
        with patch.object(window, "_load_preview_audio"):
            window._show_transcript_result(str(root / "sample.mp3"), [
                {"start": row, "end": row + 1, "text": f"Sentence {row}."}
                for row in range(60)
            ])
        QTest.qWait(20)
        for view, edge_name in (
            (window.library.record_list, "scrollTopSeparator"),
            (window.transcript_list, "transcriptScrollFade"),
        ):
            with self.subTest(view=view.objectName()):
                edge = view.parentWidget().findChild(QFrame, edge_name)
                scrollbar = view.verticalScrollBar()
                bounds = view.geometry()
                self.assertGreater(scrollbar.maximum(), scrollbar.minimum())
                self.assertTrue(edge.isHidden())
                scrollbar.setValue(scrollbar.maximum())
                self.app.processEvents()
                self.assertTrue(edge.isVisible())
                self.assertEqual(view.geometry(), bounds)
                scrollbar.setValue(scrollbar.minimum())
                self.app.processEvents()
                self.assertTrue(edge.isHidden())
                self.assertEqual(view.geometry(), bounds)

    def test_marks_panel_stays_in_place_when_return_to_playback_appears(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
        self.addCleanup(window.close)
        window.show()
        items = [{"start": row, "end": row + 1, "text": f"Sentence {row}."} for row in range(60)]
        with patch.object(window, "_load_preview_audio"):
            window._show_transcript_result(str(root / "first.mp3"), items)
            window.marks_button.click()
            window._show_transcript_result(str(root / "second.mp3"), items)
        QTest.qWait(20)

        view = window.transcript_list
        window._highlight_transcript_row(0)
        original_marks = window.marks_panel.geometry()
        original_transcript = view.geometry()
        self.assertTrue(window.marks_panel.isVisible())
        self.assertTrue(window.return_to_playback_button.isHidden())
        scrollbar = view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        view.manual_scroll.emit()
        self.app.processEvents()
        self.assertTrue(window.return_to_playback_button.isVisible())
        self.assertEqual(window.marks_panel.geometry(), original_marks)
        self.assertEqual(view.geometry(), original_transcript)

        QTest.mouseClick(window.return_to_playback_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(window.return_to_playback_button.isHidden())
        self.assertTrue(view.playback_row_is_visible(0))
        self.assertEqual(window.marks_panel.geometry(), original_marks)

    def test_mark_repeat_field_displays_default_and_saved_count(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
        for saved, expected in ((None, 3), (12, 12)):
            with self.subTest(saved=saved):
                if saved is not None:
                    settings.setValue("markRepeatCount", saved)
                window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
                try:
                    window.show()
                    window._show_transcript_result(str(root / "sample.mp3"), [
                        {"start": 0.0, "end": 1.0, "text": "Sample."},
                    ])
                    window.marks_button.click()
                    QTest.qWait(20)
                    editor = window.mark_repeat_count.lineEdit()
                    self.assertTrue(editor.isVisible())
                    self.assertEqual(editor.text(), str(expected))
                    self.assertEqual(window.mark_repeat_count.accessibleName(), "单句播放次数")
                    self.assertTrue(window.marks_panel.rect().contains(window.play_marks_button.geometry()))
                    self.assertGreater(editor.width(), editor.fontMetrics().horizontalAdvance(editor.text()))
                finally:
                    window.close()

    def test_mark_queue_repeats_resolved_ranges_with_context_in_time_order(self):
        class FakePlayer:
            def __init__(self):
                self.current_position = 0
                self.played = []
                self.running = False

            def position(self):
                return self.current_position

            def setPosition(self, position):
                self.current_position = position

            def duration(self):
                return 5650

            def isSeekable(self):
                return True

            def mediaStatus(self):
                return QMediaPlayer.MediaStatus.LoadedMedia

            def playbackState(self):
                return (QMediaPlayer.PlaybackState.PlayingState if self.running
                        else QMediaPlayer.PlaybackState.PausedState)

            def play(self):
                self.running = True
                self.played.append(self.current_position)

            def pause(self):
                self.running = False

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
            window = MainWindow(HistoryStore(root / "history.json"), settings=settings)
            self.addCleanup(window.deleteLater)
            window._preview_items = [
                {"start": 0.1, "end": 0.4, "text": "first"},
                {"start": 1.0, "end": 2.0, "text": "one two", "words": [
                    {"offset": 4, "length": 3, "start": 1.5, "end": 1.8},
                ]},
                {"start": 2.2, "end": 2.3, "text": "and"},
                {"start": 3.0, "end": 4.0, "text": "three four"},
                {"start": 5.0, "end": 5.5, "text": "five"},
            ]
            def spoken(time, start, text):
                return {"time": time, "start": start, "text": text, "type": "original"}

            # Overlapping context plays continuously within a mark. The longer gap is skipped.
            window._transcript_marks = [
                [spoken(1000, 4, "two"), spoken(2200, 0, "and"), spoken(5000, 0, "five")],
                [spoken(100, 0, "first")],
                [spoken(3000, 0, "three")],
                [spoken(5000, 0, "five")],
            ]
            window._refresh_transcript_marks()
            window._preview_key = window._playing_key = "record"
            player = FakePlayer()
            window.media_player = player
            window._player_duration = player.duration()
            self.assertEqual(window.mark_repeat_count.value(), 3)
            self.assertFalse(window.play_marks_button.icon().isNull())
            play_icon = window.play_marks_button.icon().cacheKey()
            window.play_marks_button.click()
            self.assertNotEqual(window.play_marks_button.icon().cacheKey(), play_icon)
            self.assertIn("1 条标记", window.mark_playback_notice.text())

            for boundary in [700] * 3 + [2600, 5650] * 3 + [5650] * 3:
                player.current_position = boundary - 1
                window._check_mark_boundary()
                self.assertTrue(player.running)
                player.current_position = boundary
                window._check_mark_boundary()

            self.assertEqual(player.played, [0] * 3 + [1300, 4800] * 3 + [4800] * 3)
            self.assertFalse(player.running)
            self.assertEqual(player.position(), 5650)
            self.assertIsNone(window._mark_playback)
            self.assertEqual(window.play_marks_button.text(), "播放所有标记")
            window.mark_repeat_count.setValue(2)
            self.assertEqual(settings.value("markRepeatCount", type=int), 2)
            player.played.clear()
            window.play_marks_button.click()
            for boundary in [700] * 2 + [2600, 5650] * 2 + [5650] * 2:
                player.current_position = boundary
                window._check_mark_boundary()
            self.assertEqual(player.played, [0] * 2 + [1300, 4800] * 2 + [4800] * 2)
            self.assertFalse(player.running)

            # Two marks in the same untimed sentence stay separate. Two matching
            # rows at 1s make the sentence ambiguous, but only one has word timing.
            window._preview_items.append({"start": 1.0, "end": 2.4, "text": "one two"})
            window._transcript_marks = [
                [spoken(1000, 4, "two")], [spoken(3000, 0, "three")], [spoken(3000, 6, "four")],
            ]
            window._refresh_transcript_marks()
            self.assertFalse(window.mark_scope.currentData())
            window.mark_scope.setCurrentText("听所在整句")
            self.assertTrue(settings.value("markWholeSentence", type=bool))
            window.mark_repeat_count.setValue(1)
            player.played.clear()
            window.play_marks_button.click()
            self.assertFalse(window.mark_scope.isEnabled())
            for row, end in enumerate([2100, 4000, 4000]):
                self.assertEqual(window.marks_list.currentRow(), row)
                player.current_position = end
                window._check_mark_boundary()
            self.assertEqual(player.played, [1300, 3000, 3000])
            self.assertIsNone(window._mark_playback)
            self.assertTrue(window.mark_scope.isEnabled())

            # Start on the second mark even though the third uses the same audio.
            window.marks_list.setCurrentRow(1)
            player.played.clear()
            window.play_marks_button.click()
            for row in [1, 2]:
                self.assertEqual(window.marks_list.currentRow(), row)
                player.current_position = 4000
                window._check_mark_boundary()
            self.assertEqual(player.played, [3000, 3000])
            self.assertIsNone(window._mark_playback)

            # The last mark has no word timings in excerpt mode.
            window.mark_scope.setCurrentText("仅听标记")
            window.marks_list.setCurrentRow(2)
            player.played.clear()
            window.play_marks_button.click()
            self.assertEqual(player.played, [])
            self.assertIsNone(window._mark_playback)
            window.marks_list.clearSelection()
            window.play_marks_button.click()
            self.assertEqual(window.marks_list.currentRow(), 0)
            self.assertEqual(player.played, [1300])
            window._stop_mark_playback(pause=True)

    def test_playback_speed_control_updates_player(self):
        class FakePlayer:
            def __init__(self):
                self.rate = None

            def setPlaybackRate(self, rate):
                self.rate = rate

        window = MainWindow()
        fake_player = FakePlayer()
        window.media_player = fake_player

        for label, rate in (("0.5×", 0.5), ("1.5×", 1.5)):
            with self.subTest(speed=label):
                window.speed_combo.setCurrentText(label)
                self.assertEqual(fake_player.rate, rate)

    def test_space_key_toggles_playback_on_result_page(self):
        class FakePlayer:
            def __init__(self):
                self.state = QMediaPlayer.PlaybackState.StoppedState
                self.play_count = 0
                self.pause_count = 0

            def playbackState(self):
                return self.state

            def position(self):
                return 0

            def play(self):
                self.state = QMediaPlayer.PlaybackState.PlayingState
                self.play_count += 1

            def pause(self):
                self.state = QMediaPlayer.PlaybackState.PausedState
                self.pause_count += 1

        window = MainWindow()
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 0.0, "end": 1.0, "text": "Listen."}],
        )
        fake_player = FakePlayer()
        window.media_player = fake_player
        window.show()
        window.transcript_list.setFocus()
        self.app.processEvents()

        QTest.keyClick(window.transcript_list, Qt.Key.Key_Space)
        QTest.keyClick(window.transcript_list, Qt.Key.Key_Space)

        self.assertEqual(fake_player.play_count, 1)
        self.assertEqual(fake_player.pause_count, 1)
        self.assertEqual(window.play_button.toolTip(), "播放/暂停（空格键）")

        window.page_stack.setCurrentWidget(window.initial_page)
        window.setFocus()
        self.app.processEvents()
        QTest.keyClick(window, Qt.Key.Key_Space)
        self.assertEqual(fake_player.play_count, 1)
        self.assertEqual(fake_player.pause_count, 1)

    def test_segment_repeats_requested_number_then_continues(self):
        class FakePlayingPlayer:
            def __init__(self):
                self.current_position = 0
                self.seek_positions = []

            def position(self):
                return self.current_position

            def playbackState(self):
                return QMediaPlayer.PlaybackState.PlayingState

            def setPosition(self, position):
                self.current_position = position
                self.seek_positions.append(position)

            def play(self):
                pass

        window = MainWindow()
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 0.0, "end": 1.0, "text": "Repeat me."}],
        )
        fake_player = FakePlayingPlayer()
        window.media_player = fake_player
        window.repeat_combo.setCurrentText("3 遍")

        window._on_player_position_changed(900)
        window._on_player_position_changed(0)
        window._on_player_position_changed(900)
        window._on_player_position_changed(0)
        window._on_player_position_changed(900)

        self.assertEqual(fake_player.seek_positions, [0, 0])
        self.assertEqual(window.repeat_status_label.text(), "第 3 / 3 遍")

    @patch("desktop_app.write_outputs")
    @patch("desktop_app.transcribe")
    def test_worker_uses_custom_output_name(self, transcribe_mock, write_mock):
        transcribe_mock.return_value = (
            [TranscriptSegment(0.0, 1.0, "Hello")],
            [],
            {"language": "en"},
        )
        write_mock.return_value = [Path("/tmp/meeting-notes/meeting-notes.txt")]
        worker = TranscriptionWorker(
            source=__file__,
            model="small",
            language="en",
            output_dir=Path("/tmp"),
            dialogue=False,
            speakers=None,
            output_name="meeting-notes",
        )

        worker.run()

        self.assertEqual(write_mock.call_args.kwargs["stem"], "meeting-notes")
        self.assertEqual(
            write_mock.call_args.kwargs["output_dir"],
            Path("/tmp/meeting-notes"),
        )


if __name__ == "__main__":
    unittest.main()

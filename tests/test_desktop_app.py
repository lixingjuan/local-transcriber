import json
import os
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from bbc_learning import REAL_EASY_ENGLISH, Episode
from desktop_app import (
    APP_DISPLAY_NAME,
    BbcBatch,
    BbcCatalogDialog,
    DESKTOP_LANGUAGE,
    ElidedLabel,
    HistoryDialog,
    INTERNAL_APP_NAME,
    LinkImportDialog,
    MainWindow,
    TranscriptionWorker,
)
from history_store import HistoryStore
from transcribe import TranscriptSegment


class DesktopAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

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
            self.addCleanup(window.close)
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
                self.assertEqual(window.reader_title.fullText(), episode.title)
                self.assertEqual(window.bbc_resource_buttons["worksheet_url"].property("bbcUrl"), worksheet)
                mobile = cloud / "转写资料" / episode.folder
                payload = json.loads((mobile / "transcript.json").read_text(encoding="utf-8"))
                self.assertEqual(payload["metadata"]["bbc_episode"]["worksheet_url"], worksheet)
                self.assertEqual(payload["metadata"]["source"], "audio.mp3")
                self.assertEqual(payload["segments"][0]["translation"], "")
                self.assertEqual((mobile / "audio.mp3").read_bytes(), source.read_bytes())
                window._select_bbc_episode(url + "?from=share")
                self.assertIs(window.page_stack.currentWidget(), window.reader_page)
                self.assertEqual(len(window.history_store.list_records()), 1)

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

    def test_history_groups_bbc_programmes_without_selecting_headings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = HistoryStore(root / "history.json")
            inserted = {}
            for folder, title in (
                ("BBC-6ME-261126", "Gen Z"), ("BBC-REE-261127", "Tea"),
                ("BBC-REE-261120", "Embarrassment"), ("interview", "Interview"),
            ):
                inserted[title] = store.upsert(title=title, result_path=root / folder / "transcript.json",
                                               media_path=root / folder / "audio.mp3")
            dialog = HistoryDialog(store.list_records())
            self.addCleanup(dialog.close)
            rows = [dialog.record_list.item(i) for i in range(dialog.record_list.count())]
            self.assertEqual([row.text().splitlines()[0] for row in rows], [
                "BBC · 6 Minute English", "Gen Z", "BBC · Real Easy English", "Tea",
                "Embarrassment", "其他转写", "Interview",
            ])
            self.assertFalse(rows[0].flags() & Qt.ItemFlag.ItemIsSelectable)
            self.assertEqual(dialog._current_record_id(), inserted["Gen Z"].id)
            dialog.record_list.setCurrentItem(rows[3])
            dialog.set_records(store.list_records())
            self.assertEqual(dialog._current_record_id(), inserted["Tea"].id)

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

            def resolve_episode_by_url(url, selected):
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
                patch.object(QMessageBox, "information") as summary,
            ):
                window._prepare_bbc_selection(episodes)
                self.assertEqual(window.start_button.text(), "导入 2 期")
                window.start_transcription()
                for _ in range(100):
                    if summary.called:
                        break
                    QTest.qWait(20)
                self.assertIsNone(window.thread)
                self.assertCountEqual([call.args[0] for call in resolve.call_args_list], [e.url for e in episodes[1:]])
                self.assertEqual([record.title for record in window.history_store.list_records()], ["261112"])
                self.assertIn("1 / 2", summary.call_args.args[2])
                self.assertIn("261119：音频暂不可用", summary.call_args.args[2])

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
                patch("desktop_app.resolve_episode", side_effect=lambda url, episode: episode),
                patch("desktop_app.download_episode_audio", side_effect=download),
                patch("desktop_app.load_whisper_model", return_value=object()) as load,
                patch("desktop_app.transcribe", side_effect=transcribe_episode),
                patch.object(QMessageBox, "information") as summary,
            ):
                window._prepare_bbc_selection(episodes)
                window.start_transcription()
                for _ in range(300):
                    if summary.called:
                        break
                    QTest.qWait(20)
                self.assertIsNone(window.thread)
                self.assertEqual(transcribed, [episode.id for episode in episodes])
                load.assert_called_once()
                self.assertEqual(models, [load.return_value] * len(episodes))
                self.assertIn("3 / 3", summary.call_args.args[2])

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
            patch.object(QMessageBox, "information") as summary,
        ):
            window._prepare_bbc_selection(episodes)
            window._finish_bbc_batch_episode("cancelled")
        start.assert_not_called()
        self.assertIsNone(window._bbc_batch)
        self.assertIn("已停止", summary.call_args.args[1])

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
        self.assertEqual(window.windowTitle(), "声迹")
        self.assertEqual(INTERNAL_APP_NAME, "本地音视频转文字")
        self.assertFalse(window.windowIcon().isNull())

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

    def test_initial_state_only_shows_import_page(self):
        window = MainWindow()

        self.assertIs(window.page_stack.currentWidget(), window.initial_page)
        self.assertFalse(window.workspace_page.isVisibleTo(window))
        self.assertEqual(window.initial_content.width(), 760)
        self.assertEqual(window.drop_area.height(), 244)
        self.assertEqual(window.history_button.text(), "查看记录")
        self.assertEqual(window.open_result_button.text(), "导入 JSON")
        self.assertEqual(window.history_button.objectName(), "homeHistoryButton")
        self.assertEqual(window.open_result_button.objectName(), "linkButton")
        self.assertFalse(window.home_brand_icon.pixmap().isNull())

    def test_home_content_stays_readable_in_wide_window_without_animation(self):
        window = MainWindow()
        window.resize(1800, 900)
        window.show()
        self.app.processEvents()

        self.assertEqual(window.initial_content.width(), 760)

        self.assertFalse(hasattr(window, "_home_animations"))
        self.assertIsNone(window.home_header.graphicsEffect())
        self.assertIsNone(window.home_footer.graphicsEffect())
        window.close()

    def test_home_import_actions_do_not_overlap(self):
        window = MainWindow()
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
            self.assertEqual(window.last_output_dir, folder.resolve())
            self.assertEqual(window.source_edit.text(), str(media_path.resolve()))
            records = history_store.list_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].title, "meeting")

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
            dialog = HistoryDialog(history_store.list_records(), window)

            window._open_history_record(record.id, dialog)

            self.assertIs(window.page_stack.currentWidget(), window.reader_page)
            self.assertEqual(window.transcript_list.count(), 1)
            self.assertEqual(window.reader_title.text(), "Lesson")
            self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)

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

    def test_output_name_validation_controls_start_action(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window.output_name_edit.setText("meeting/notes")
        self.assertTrue(window.output_name_error.isVisibleTo(window))
        self.assertFalse(window.start_button.isEnabled())

        window.output_name_edit.setText("meeting-notes")
        self.assertFalse(window.output_name_error.isVisibleTo(window))
        self.assertTrue(window.start_button.isEnabled())

    def test_cancel_configuration_returns_to_import(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window.cancel_setup_button.click()

        self.assertIs(window.page_stack.currentWidget(), window.initial_page)
        self.assertEqual(window.source_edit.text(), "")

    def test_processing_stage_uses_full_width_execution_page(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window._update_execution_summary()
        window._set_details_visible(True)
        window._on_stage("正在识别语音…")

        self.assertIs(window.page_stack.currentWidget(), window.execution_page)
        self.assertEqual(window.execution_title.text(), "正在识别语音")
        self.assertIn("●  识别语音", window.stage_timeline.text())
        self.assertIn("标准（small，推荐）", window.execution_config_summary.text())

    def test_cancelled_task_returns_to_configuration_workspace(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")
        window._set_details_visible(True)
        window._task_outcome = "cancelled"

        window._on_thread_finished()

        self.assertIs(window.page_stack.currentWidget(), window.workspace_page)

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
        self.assertIs(window.page_stack.currentWidget(), window.initial_page)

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

    def test_result_reader_back_button_returns_home(self):
        window = MainWindow()
        window.source_edit.setText("/tmp/example.mp3")
        window._show_transcript_result(
            "/tmp/example.mp3",
            [{"start": 0.0, "end": 1.0, "text": "First."}],
        )

        window.reader_back_button.click()

        self.assertIs(window.page_stack.currentWidget(), window.initial_page)
        self.assertEqual(window.source_edit.text(), "")
        self.assertEqual(window.reader_back_button.toolTip(), "返回首页")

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

    def test_clicking_transcript_seeks_and_plays(self):
        class FakePlayer:
            def __init__(self):
                self.position = None
                self.played = False

            def setPosition(self, position):
                self.position = position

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

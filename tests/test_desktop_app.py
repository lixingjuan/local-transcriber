import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from desktop_app import (
    DESKTOP_LANGUAGE,
    LinkImportDialog,
    MainWindow,
    TranscriptionWorker,
)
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

    def test_initial_state_only_shows_import_page(self):
        window = MainWindow()

        self.assertIs(window.page_stack.currentWidget(), window.initial_page)
        self.assertFalse(window.workspace_page.isVisibleTo(window))
        self.assertEqual(window.initial_content.width(), 820)
        self.assertEqual(window.drop_area.height(), 300)

    def test_selecting_source_opens_workspace(self):
        window = MainWindow()

        window.set_source("/tmp/example.mp3")

        self.assertIs(window.page_stack.currentWidget(), window.workspace_page)
        self.assertEqual(window.workspace_source_name.text(), "example.mp3")
        self.assertEqual(window.config_title.text(), "准备转写")
        self.assertEqual(window.control_panel.width(), 760)
        self.assertEqual(window.output_name_edit.text(), "example")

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

    @patch("desktop_app.write_outputs")
    @patch("desktop_app.transcribe")
    def test_worker_uses_custom_output_name(self, transcribe_mock, write_mock):
        transcribe_mock.return_value = (
            [TranscriptSegment(0.0, 1.0, "Hello")],
            [],
            {"language": "en"},
        )
        write_mock.return_value = [Path("/tmp/meeting-notes.txt")]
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


if __name__ == "__main__":
    unittest.main()

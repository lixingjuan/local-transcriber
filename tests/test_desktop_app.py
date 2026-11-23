import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from desktop_app import (
    DESKTOP_LANGUAGE,
    LinkImportDialog,
    MainWindow,
    TranscriptionWorker,
)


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
        self.assertEqual(window.detail_title.text(), "准备转写")

    def test_processing_stage_uses_right_detail_panel(self):
        window = MainWindow()
        window.set_source("/tmp/example.mp3")

        window._set_details_visible(True)
        window._on_stage("正在识别语音…")

        self.assertEqual(window.detail_stack.currentIndex(), 1)
        self.assertEqual(window.detail_title.text(), "正在识别语音")
        self.assertIn("●  识别语音", window.stage_timeline.text())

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


if __name__ == "__main__":
    unittest.main()

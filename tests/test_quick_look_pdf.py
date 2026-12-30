"""v1.4.0: Quick Look の PDF プレビューに異常なファイルを与えた場合のテスト。

壊れた PDF でも例外やクラッシュにならず、読み込み失敗として
フォールバック表示に切り替わることを確認する (オフスクリーン実行)。
"""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

from PySide6.QtPdf import QPdfDocument  # noqa: E402
from PySide6.QtPdfWidgets import QPdfView  # noqa: E402
from PySide6.QtWidgets import QLabel  # noqa: E402

from ui.quick_look_dialog import QuickLookDialog  # noqa: E402


def _write_bytes(directory, name, data: bytes) -> str:
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _make_valid_pdf(directory) -> str:
    """QPdfWriter で正規の PDF を1つ作る (正常系の対照用)。"""
    from PySide6.QtGui import QPdfWriter, QPainter

    path = os.path.join(directory, "valid.pdf")
    writer = QPdfWriter(path)
    painter = QPainter(writer)
    painter.drawText(100, 100, "hello pdf")
    painter.end()
    return path


class AbnormalPdfDocumentTests(unittest.TestCase):
    """QPdfDocument が異常なファイルを Ready と誤判定しないこと。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _status(self, path):
        document = QPdfDocument()
        document.load(path)
        return document.status()

    def test_empty_file_is_not_ready(self):
        path = _write_bytes(self.dir, "empty.pdf", b"")
        self.assertNotEqual(self._status(path), QPdfDocument.Status.Ready)

    def test_garbage_file_is_not_ready(self):
        path = _write_bytes(self.dir, "garbage.pdf", b"this is not a pdf at all" * 16)
        self.assertNotEqual(self._status(path), QPdfDocument.Status.Ready)

    def test_truncated_header_is_not_ready(self):
        path = _write_bytes(self.dir, "truncated.pdf", b"%PDF-1.4\n1 0 obj\n<<")
        self.assertNotEqual(self._status(path), QPdfDocument.Status.Ready)

    def test_header_with_random_tail_is_not_ready(self):
        path = _write_bytes(self.dir, "random.pdf", b"%PDF-1.7\n" + bytes(range(256)) * 8)
        self.assertNotEqual(self._status(path), QPdfDocument.Status.Ready)

    def test_valid_pdf_is_ready(self):
        path = _make_valid_pdf(self.dir)
        self.assertEqual(self._status(path), QPdfDocument.Status.Ready)


class AbnormalPdfDialogTests(unittest.TestCase):
    """QuickLookDialog が異常な PDF で落ちず、案内表示に切り替わること。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_dialog_falls_back_for_garbage_pdf(self):
        path = _write_bytes(self.dir, "garbage.pdf", b"not a pdf" * 32)
        dialog = QuickLookDialog(path)
        try:
            labels = [w.text() for w in dialog.findChildren(QLabel)]
            self.assertTrue(any("読み込めませんでした" in t for t in labels))
            self.assertEqual(dialog.findChildren(QPdfView), [])
        finally:
            dialog.close()

    def test_dialog_falls_back_for_empty_pdf(self):
        path = _write_bytes(self.dir, "empty.pdf", b"")
        dialog = QuickLookDialog(path)
        try:
            labels = [w.text() for w in dialog.findChildren(QLabel)]
            self.assertTrue(any("読み込めませんでした" in t for t in labels))
        finally:
            dialog.close()

    def test_dialog_shows_view_for_valid_pdf(self):
        path = _make_valid_pdf(self.dir)
        dialog = QuickLookDialog(path)
        try:
            self.assertEqual(len(dialog.findChildren(QPdfView)), 1)
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()

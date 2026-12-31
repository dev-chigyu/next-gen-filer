import logging
import os
import subprocess
from datetime import datetime
from PySide6.QtCore import QDir, QThread, Signal, Qt
from core.size_worker import retain_worker
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLineEdit, 
    QPushButton, QTableWidget, QTableWidgetItem, QLabel
)

class SearchWorker(QThread):
    # 見つけた項目のリスト [(パス, サイズ, 更新日時), ...]。1件ごとに
    # 送ると数千件で UI が固まるため、まとめて送る
    found_file = Signal(object)

    BATCH_SIZE = 50

    def __init__(self, root_dir, keyword):
        super().__init__()
        self.root_dir = root_dir
        self.keyword = keyword.lower()
        self.is_running = True

    def run(self):
        batch = []
        try:
            for current_root, dirs, files in os.walk(self.root_dir):
                if not self.is_running:
                    break
                for file in files:
                    if not self.is_running:
                        break
                    if self.keyword in file.lower():
                        full_path = os.path.join(current_root, file)
                        try:
                            stat = os.stat(full_path)
                            size_str = f"{stat.st_size / 1024:.1f} KB"
                            try:
                                date_str = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                            except (OSError, OverflowError, ValueError):
                                date_str = ""  # 極端なタイムスタンプで落とさない
                            batch.append((full_path, size_str, date_str))
                            if len(batch) >= self.BATCH_SIZE:
                                self.found_file.emit(batch)
                                batch = []
                        except Exception:
                            pass
            if batch and self.is_running:
                self.found_file.emit(batch)
        except Exception:
            logging.getLogger("NextGenFiler").exception(
                "ファイル検索中にエラーが発生しました: %s", self.root_dir
            )

    def stop(self):
        self.is_running = False


class SearchDialog(QDialog):
    def __init__(self, current_path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ファイル検索 (Ctrl+Shift+F)")
        self.resize(800, 500)
        self.search_root = current_path if current_path and os.path.isdir(current_path) else "C:\\"
        self.worker = None

        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)

        # 検索条件入力レイアウト
        input_layout = QHBoxLayout()
        self.keyword_input = QLineEdit()
        self.keyword_input.setPlaceholderText("検索キーワードを入力...")
        self.keyword_input.returnPressed.connect(self.start_search)
        input_layout.addWidget(self.keyword_input)

        self.search_btn = QPushButton("検索開始")
        self.search_btn.clicked.connect(self.start_search)
        input_layout.addWidget(self.search_btn)
        layout.addLayout(input_layout)

        # 結果表示テーブル
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["ファイルパス", "サイズ", "更新日時"])
        self.table.setColumnWidth(0, 500)
        self.table.setColumnWidth(1, 100)
        self.table.setColumnWidth(2, 150)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.doubleClicked.connect(self.open_file_location)
        layout.addWidget(self.table)

        self.status_label = QLabel(f"検索対象ルート: {self.search_root}")
        layout.addWidget(self.status_label)

    def start_search(self):
        keyword = self.keyword_input.text().strip()
        if not keyword:
            return

        self._stop_worker()

        self.table.setRowCount(0)
        self.status_label.setText("検索中...")

        self.worker = SearchWorker(self.search_root, keyword)
        self.worker.found_file.connect(self.add_result_rows)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.start()

    def _on_worker_finished(self):
        worker = self.sender()
        if worker is self.worker:
            self.worker = None
            self.status_label.setText("検索完了")
        if worker is not None:
            worker.deleteLater()

    def add_result_rows(self, batch):
        if self.sender() is not self.worker:
            return  # 中止した古い検索の結果は混ぜない
        self.table.setUpdatesEnabled(False)
        try:
            for path, size, date in batch:
                row = self.table.rowCount()
                self.table.insertRow(row)
                self.table.setItem(row, 0, QTableWidgetItem(path))
                self.table.setItem(row, 1, QTableWidgetItem(size))
                self.table.setItem(row, 2, QTableWidgetItem(date))
        finally:
            self.table.setUpdatesEnabled(True)

    def open_file_location(self):
        row = self.table.currentRow()
        if row >= 0:
            path_item = self.table.item(row, 0)
            if path_item:
                path = path_item.text()
                try:
                    subprocess.Popen(["explorer", "/select,", QDir.toNativeSeparators(path)])
                except Exception:
                    pass

    def _stop_worker(self):
        # UI を待たせない。終了通知 (finished) を受けてから破棄するので、
        # 遅いフォルダで検索が長引いても実行中スレッドの破棄にならない
        worker = self.worker
        self.worker = None
        if worker is None:
            return
        try:
            worker.found_file.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            worker.finished.disconnect(self._on_worker_finished)
        except (RuntimeError, TypeError):
            pass
        worker.stop()
        # 参照を手放しても実行中スレッドが破棄されないよう保持する
        retain_worker(worker)

    def reject(self):
        # Esc では closeEvent が呼ばれないため、ここでも後片付けする
        self._stop_worker()
        super().reject()

    def closeEvent(self, event):
        self._stop_worker()
        event.accept()
import logging
import os
import subprocess
import threading
from datetime import datetime
from PySide6.QtCore import QDir, QThread, Signal, Slot, Qt
from core import file_ops
from core.size_worker import retain_worker
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLineEdit, 
    QPushButton, QTableWidget, QTableWidgetItem, QLabel
)

def _has_hidden_attribute(path: str) -> bool:
    """Windows の隠し属性 (FILE_ATTRIBUTE_HIDDEN) が付いているか。非 Windows では False。

    ui/pane_widget.FolderSearchWorker と同じ判定 (あちらを import すると
    ペイン全体を引き込むため、ここに小さく複製している)。
    """
    if os.name != "nt":
        return False
    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(path)
    except Exception:  # noqa: BLE001 - 判定できなければ隠し扱いしない
        return False
    return attrs != 0xFFFFFFFF and bool(attrs & 0x2)  # FILE_ATTRIBUTE_HIDDEN


class SearchWorker(QThread):
    """検索ルート以下を再帰的にファイル名検索する (UI を固めないため別スレッド)。

    FolderSearchWorker (ui/pane_widget.py) と挙動をそろえる:
    - 結果は MAX_RESULTS 件で打ち切り、done で打ち切ったことを知らせる
    - show_hidden=False のときは隠しフォルダへ入らず、隠しファイルも返さない
    - リンク (シンボリックリンク / ジャンクション) はたどらず、結果にも出さない
      (リンク先が検索ルートの外だったり、循環して終わらなくなったりするのを防ぐ)
    """

    # 見つけた項目のリスト [(パス, サイズ, 更新日時), ...]。1件ごとに
    # 送ると数千件で UI が固まるため、まとめて送る
    found_file = Signal(object)
    done = Signal(int, bool)  # 件数, 上限で打ち切ったか

    MAX_RESULTS = 10000
    BATCH_SIZE = 50

    def __init__(self, root_dir, keyword, show_hidden=False):
        super().__init__()
        self.root_dir = root_dir
        self.keyword = keyword.casefold()
        self.show_hidden = show_hidden
        self._stopped = threading.Event()

    @property
    def is_running(self):
        return not self._stopped.is_set()

    def stop(self):
        self._stopped.set()

    # retain_worker / 終了処理が cancel() を呼ぶ場合にも備える
    cancel = stop

    def run(self):
        count = 0
        truncated = False
        batch = []
        try:
            for current_root, dirs, files in os.walk(self.root_dir):
                if self._stopped.is_set():
                    break
                # リンク先へは入らない。隠しフォルダも (表示設定が無ければ) 入らない
                dirs[:] = [
                    d for d in dirs
                    if not file_ops.is_link_like(os.path.join(current_root, d))
                    and (self.show_hidden or not d.startswith("."))
                    and (self.show_hidden
                         or not _has_hidden_attribute(os.path.join(current_root, d)))
                ]
                for file in files:
                    if self._stopped.is_set():
                        break
                    if not self.show_hidden and file.startswith("."):
                        continue
                    if self.keyword not in file.casefold():
                        continue
                    full_path = os.path.join(current_root, file)
                    if file_ops.is_link_like(full_path):
                        continue
                    if not self.show_hidden and _has_hidden_attribute(full_path):
                        continue
                    try:
                        stat = os.stat(full_path)
                    except OSError:
                        continue
                    size_str = f"{stat.st_size / 1024:.1f} KB"
                    try:
                        date_str = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                    except (OSError, OverflowError, ValueError):
                        date_str = ""  # 極端なタイムスタンプで落とさない
                    batch.append((full_path, size_str, date_str))
                    count += 1
                    if len(batch) >= self.BATCH_SIZE:
                        self.found_file.emit(batch)
                        batch = []
                    if count >= self.MAX_RESULTS:
                        truncated = True
                        break
                if truncated:
                    break
        except Exception:
            logging.getLogger("NextGenFiler").exception(
                "ファイル検索中にエラーが発生しました: %s", self.root_dir
            )
        if batch and not self._stopped.is_set():
            self.found_file.emit(batch)
        if not self._stopped.is_set():
            self.done.emit(count, truncated)


class SearchDialog(QDialog):
    def __init__(self, current_path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ファイル検索 (Ctrl+Shift+F)")
        self.resize(800, 500)
        self.search_root = current_path if current_path and os.path.isdir(current_path) else "C:\\"
        self.worker = None
        self._done_received = False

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

        # パスは外部由来の文字列なので、リッチテキストとして解釈させない
        self.status_label = QLabel(f"検索対象ルート: {self.search_root}")
        self.status_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status_label)

    def start_search(self):
        keyword = self.keyword_input.text().strip()
        if not keyword:
            return

        self._stop_worker()

        self.table.setRowCount(0)
        self.status_label.setText("検索中...")
        self._done_received = False

        self.worker = SearchWorker(self.search_root, keyword)
        # ワーカースレッドからの通知は UI スレッドで受けることを明示する
        self.worker.found_file.connect(self.add_result_rows, Qt.QueuedConnection)
        self.worker.done.connect(self._on_search_done, Qt.QueuedConnection)
        self.worker.finished.connect(self._on_worker_finished, Qt.QueuedConnection)
        self.worker.start()

    @Slot(int, bool)
    def _on_search_done(self, count, truncated):
        if self.sender() is not self.worker:
            return  # 中止した古い検索の結果は混ぜない
        self._done_received = True
        note = f"（上限 {SearchWorker.MAX_RESULTS:,} 件で打ち切りました）" if truncated else ""
        self.status_label.setText(f"検索完了: {count:,} 件{note}")

    @Slot()
    def _on_worker_finished(self):
        worker = self.sender()
        if worker is self.worker:
            self.worker = None
            if not self._done_received:
                # done が来ないまま終わった場合 (エラー等) の表示
                self.status_label.setText("検索完了")
        if worker is not None:
            worker.deleteLater()

    @Slot(object)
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
        for signal in (worker.found_file, worker.done, worker.finished):
            try:
                signal.disconnect()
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
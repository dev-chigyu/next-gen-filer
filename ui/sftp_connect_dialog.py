"""SFTP 接続ダイアログ。

core/network_fs.SFTPManager の現在の仕様に合わせている:
- 一覧は RemoteEntry (データクラス) で返る
- 未確認のホスト鍵は、フィンガープリントを見せてユーザーが信頼した場合だけ保存して再接続する
- 鍵認証 (秘密鍵ファイル + パスフレーズ) にも対応する
- known_hosts は OpenSSH の ~/.ssh/known_hosts とは別の、アプリ専用ファイルを使う
  (アプリが書き換えて OpenSSH 側の記録を壊さないため)
"""
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

try:
    import shiboken6
except ImportError:  # 判定できない環境では通常の try/except に任せる
    shiboken6 = None

from PySide6.QtWidgets import (
    QDialog, QFileDialog, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from core import file_ops
from core.network_fs import (
    ChangedHostKeyError,
    PassphraseRequired,
    SFTPManager,
    UnknownHostKeyError,
)
from core.size_worker import retain_worker


def _plain_message_box(parent, icon, title, text, buttons=QMessageBox.Ok,
                       default_button=QMessageBox.NoButton):
    """外部由来の文字列 (ホスト名・例外文等) をリッチテキストとして
    解釈させないメッセージボックスを出して、押されたボタンを返す。"""
    box = QMessageBox(icon, title, text, buttons, parent)
    box.setTextFormat(Qt.PlainText)
    if default_button != QMessageBox.NoButton:
        box.setDefaultButton(default_button)
    return box.exec()


class _SFTPWorker(QThread):
    """接続・一覧取得を別スレッドで実行する (UI を固めないため)。

    結果は done シグナルで (成功したか, 一覧 or 例外) として返す。
    ホスト鍵確認やパスフレーズ入力が必要な例外は、そのまま UI 側へ
    渡し、確認後に再試行する。
    キャンセルは「結果を捨てる」形で効く。接続処理そのものは途中で
    止められないため、ダイアログを閉じた場合はワーカー完了後に
    切断する (接続途中の disconnect との競合・接続リーク防止)。
    """

    done = Signal(object)

    def __init__(self, func, parent=None):
        super().__init__(parent)
        self._func = func
        self._cancelled = threading.Event()

    def cancel(self):
        self._cancelled.set()

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def run(self):
        try:
            result = self._func()
        except Exception as exc:  # noqa: BLE001 - UI 側で表示・確認する
            self.done.emit((False, exc))
            return
        self.done.emit((True, result))


class _DisconnectAfterWorker(QObject):
    """ワーカースレッドの終了後に SFTP を切断する受け口。

    ダイアログが閉じられた後でも切断だけは確実に行うため、ダイアログ
    本体ではなく独立した QObject が受ける (UI スレッドで実行される)。
    """

    def __init__(self, manager):
        super().__init__()
        self._manager = manager
        self._done = False

    @Slot()
    def run(self):
        if self._done:
            return
        self._done = True
        try:
            self._manager.disconnect()
        except Exception:  # noqa: BLE001 - 終了処理は止めない
            pass
        self.deleteLater()


class SFTPConnectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("SFTP / リモートサーバー接続")
        self.resize(650, 560)

        known_hosts_path = str(Path.home() / ".nextgenfiler" / "known_hosts")
        self.sftp_manager = SFTPManager(known_hosts_path)
        self._worker = None
        self._worker_kind = None  # "connect" | "list"
        self._closed = False
        self._connect_params = None

        self.init_ui()

    def init_ui(self):
        main_layout = QVBoxLayout(self)
        # 1. 接続情報入力グループ
        form_group = QGroupBox("接続パラメータ")
        form_layout = QVBoxLayout(form_group)

        # ホスト・ポート
        hp_layout = QHBoxLayout()
        hp_layout.addWidget(QLabel("ホスト (IP/ドメイン):"))
        self.host_input = QLineEdit()
        self.host_input.setPlaceholderText("例: 192.168.1.50 または example.com")
        hp_layout.addWidget(self.host_input)

        hp_layout.addWidget(QLabel("ポート:"))
        self.port_input = QLineEdit("22")
        self.port_input.setMaximumWidth(80)
        hp_layout.addWidget(self.port_input)
        form_layout.addLayout(hp_layout)

        # ユーザー名
        user_layout = QHBoxLayout()
        user_layout.addWidget(QLabel("ユーザー名:"))
        self.user_input = QLineEdit()
        self.user_input.setPlaceholderText("例: root, ubuntu")
        user_layout.addWidget(self.user_input)
        form_layout.addLayout(user_layout)

        # パスワード
        pwd_layout = QHBoxLayout()
        pwd_layout.addWidget(QLabel("パスワード:"))
        self.pwd_input = QLineEdit()
        self.pwd_input.setEchoMode(QLineEdit.Password)
        pwd_layout.addWidget(self.pwd_input)
        form_layout.addLayout(pwd_layout)

        # 秘密鍵ファイル (鍵認証を使う場合のみ)
        key_layout = QHBoxLayout()
        key_layout.addWidget(QLabel("秘密鍵ファイル (任意):"))
        self.key_input = QLineEdit()
        self.key_input.setPlaceholderText("鍵認証を使う場合は id_ed25519 などへのパス")
        key_layout.addWidget(self.key_input)
        browse_button = QPushButton("参照...")
        browse_button.clicked.connect(self._browse_key_file)
        key_layout.addWidget(browse_button)
        form_layout.addLayout(key_layout)

        # 秘密鍵のパスフレーズ
        pass_layout = QHBoxLayout()
        pass_layout.addWidget(QLabel("鍵のパスフレーズ (任意):"))
        self.pass_input = QLineEdit()
        self.pass_input.setEchoMode(QLineEdit.Password)
        pass_layout.addWidget(self.pass_input)
        form_layout.addLayout(pass_layout)

        # 接続ボタン
        self.btn_connect = QPushButton("🔌 SFTPサーバーに接続")
        self.btn_connect.setStyleSheet("background-color: #1f6feb; color: white; font-weight: bold; padding: 8px; border-radius: 4px;")
        self.btn_connect.clicked.connect(self.handle_connect)
        form_layout.addWidget(self.btn_connect)

        main_layout.addWidget(form_group)

        # ホスト名等を含むため、リッチテキストとして解釈させない
        self.status_label = QLabel("")
        self.status_label.setTextFormat(Qt.PlainText)
        main_layout.addWidget(self.status_label)

        # 2. 接続成功時のファイルプレビューテーブル
        preview_group = QGroupBox("リモートファイル一覧プレビュー")
        preview_layout = QVBoxLayout(preview_group)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["ファイル名", "サイズ", "種類", "更新日時"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        preview_layout.addWidget(self.table)

        main_layout.addWidget(preview_group)

    def _browse_key_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "秘密鍵ファイルを選択", str(Path.home() / ".ssh"))
        if path:
            self.key_input.setText(path)

    # ------------------------------------------------------------------
    # 接続 (ホスト鍵の確認とパスフレーズ入力を挟みながら再試行する)
    # ------------------------------------------------------------------
    def handle_connect(self):
        host = self.host_input.text().strip()
        port_str = self.port_input.text().strip()
        username = self.user_input.text().strip()
        password = self.pwd_input.text() or None
        key_filename = self.key_input.text().strip() or None
        passphrase = self.pass_input.text() or None

        if not host or not username:
            _plain_message_box(self, QMessageBox.Warning, "入力エラー",
                               "ホスト名とユーザー名は必須です。")
            return

        try:
            port = int(port_str)
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            _plain_message_box(self, QMessageBox.Warning, "入力エラー",
                               "ポート番号は 1〜65535 の半角数字で入力してください。")
            return

        self._connect_params = {
            "host": host,
            "port": port,
            "username": username,
            "password": password,
            "key_filename": key_filename,
            "passphrase": passphrase,
        }
        self._start_connect_attempt()

    def _start_connect_attempt(self):
        """接続と一覧取得をワーカースレッドで実行する (UI を固めない)。"""
        if self._closed or self._worker is not None or not self._connect_params:
            return
        params = self._connect_params
        self.btn_connect.setEnabled(False)
        self.status_label.setText("接続中...")

        def _connect_and_list():
            self.sftp_manager.connect(
                params["host"], params["port"], params["username"],
                password=params["password"],
                key_filename=params["key_filename"],
                passphrase=params["passphrase"],
            )
            return self.sftp_manager.list_dir()

        worker = _SFTPWorker(_connect_and_list, self)
        # ワーカースレッドからの通知は UI スレッドで受けることを明示する
        worker.done.connect(self._on_connect_done, Qt.QueuedConnection)
        self._worker = worker
        self._worker_kind = "connect"
        worker.start()

    def _take_finished_worker(self):
        """完了通知を受けたワーカーを取り出して後片付けする。

        戻り値は (ワーカー, 種類)。古いワーカーの通知なら (None, None)。
        """
        worker = self.sender()
        if worker is None or worker is not self._worker:
            return None, None
        kind = self._worker_kind
        self._worker = None
        self._worker_kind = None
        worker.wait()
        worker.deleteLater()
        return worker, kind

    def _dialog_alive(self) -> bool:
        """C++ 側が破棄済みのダイアログへ書き込まないための確認。"""
        return shiboken6 is None or shiboken6.isValid(self)

    @Slot(object)
    def _on_connect_done(self, outcome):
        worker, _kind = self._take_finished_worker()
        if worker is None:
            return  # 中止済みワーカーの結果は捨てる
        if self._closed or not self._dialog_alive():
            # 閉じた後に接続が完了していたら、ここで切断する (リーク防止)
            self._disconnect_safely()
            return
        self.btn_connect.setEnabled(True)
        ok, value = outcome
        params = self._connect_params or {}
        if ok:
            self.status_label.setText(
                f"接続しました: {params.get('host', '')}:{params.get('port', '')}"
            )
            _plain_message_box(
                self, QMessageBox.Information, "接続成功",
                f"SFTPサーバー ({params.get('host', '')}:{params.get('port', '')}) "
                "への接続に成功しました！",
            )
            self._show_entries(value)
            return
        exc = value
        self.status_label.setText("")
        if isinstance(exc, UnknownHostKeyError):
            if not self._confirm_unknown_host(exc.info):
                return
            try:
                self.sftp_manager.trust_host_key(exc.info)
            except Exception as save_exc:  # noqa: BLE001
                _plain_message_box(self, QMessageBox.Critical, "保存失敗",
                                   f"ホスト鍵を保存できませんでした:\n{save_exc}")
                return
            self._start_connect_attempt()
        elif isinstance(exc, ChangedHostKeyError):
            if not self._confirm_changed_host(exc.info):
                return
            try:
                # 古い鍵を先に消さず、原子的に置き換える
                # (保存失敗時に既知鍵が消えて警告が弱くなるのを防ぐ)
                self.sftp_manager.replace_host_key(exc.info)
            except Exception as save_exc:  # noqa: BLE001
                _plain_message_box(self, QMessageBox.Critical, "保存失敗",
                                   f"ホスト鍵を保存できませんでした:\n{save_exc}")
                return
            self._start_connect_attempt()
        elif isinstance(exc, PassphraseRequired):
            text, accepted = QInputDialog.getText(
                self, "パスフレーズが必要です",
                "秘密鍵のパスフレーズを入力してください:",
                QLineEdit.Password,
            )
            if not accepted:
                return
            params["passphrase"] = text
            self._start_connect_attempt()
        else:
            _plain_message_box(self, QMessageBox.Critical, "接続失敗",
                               f"サーバーへの接続に失敗しました:\n{exc}")

    def _confirm_unknown_host(self, info) -> bool:
        reply = _plain_message_box(
            self, QMessageBox.Question, "サーバーの確認",
            "初めて接続するサーバーです。サーバーの鍵が正しいか確認してください。\n\n"
            f"ホスト: {info.host}:{info.port}\n"
            f"鍵の種類: {info.key_type}\n"
            f"フィンガープリント: {info.fingerprint}\n\n"
            "この鍵を信頼して接続しますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def _confirm_changed_host(self, info) -> bool:
        stored = "\n".join(
            f"  {key_type}: {fp}" for key_type, fp in self.sftp_manager.stored_fingerprints(info.host, info.port)
        ) or "  (なし)"
        reply = _plain_message_box(
            self, QMessageBox.Warning, "サーバーの鍵が変わっています",
            "⚠️ サーバーの鍵が、以前に確認したものと異なります。\n"
            "サーバーの入れ替え、または中間者攻撃（なりすまし）の可能性があります。\n"
            "サーバーを入れ替えた心当たりがない場合は、絶対に接続しないでください。\n\n"
            f"保存済み:\n{stored}\n\n"
            f"今回提示された鍵:\n  {info.key_type}: {info.fingerprint}\n\n"
            "保存済みの古い鍵を削除し、新しい鍵を信頼し直して接続しますか？\n"
            "（フィンガープリントがサーバー管理者の提示と一致することを確認してから「はい」を選んでください）",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    # ------------------------------------------------------------------
    # 一覧表示 (RemoteEntry の属性で読む)
    # ------------------------------------------------------------------
    def load_remote_files(self):
        """一覧取得もワーカースレッドで行う。"""
        if self._closed or self._worker is not None:
            return
        self.btn_connect.setEnabled(False)
        self.status_label.setText("一覧を取得中...")
        worker = _SFTPWorker(self.sftp_manager.list_dir, self)
        worker.done.connect(self._on_list_done, Qt.QueuedConnection)
        self._worker = worker
        self._worker_kind = "list"
        worker.start()

    @Slot(object)
    def _on_list_done(self, outcome):
        worker, _kind = self._take_finished_worker()
        if worker is None:
            return  # 中止済みワーカーの結果は捨てる
        if self._closed or not self._dialog_alive():
            self._disconnect_safely()
            return
        self.btn_connect.setEnabled(True)
        ok, value = outcome
        self.status_label.setText("")
        if not ok:
            _plain_message_box(
                self, QMessageBox.Warning, "警告",
                f"ファイル一覧の取得中にエラーが発生しました: {value}",
            )
            return
        self._show_entries(value)

    def _show_entries(self, entries):
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            self.table.setItem(row, 0, QTableWidgetItem(entry.name))
            size_str = "<DIR>" if entry.is_dir else f"{file_ops.format_size(entry.size)}"
            self.table.setItem(row, 1, QTableWidgetItem(size_str))
            self.table.setItem(row, 2, QTableWidgetItem("フォルダ" if entry.is_dir else "ファイル"))
            mtime_str = ""
            if entry.mtime:
                try:
                    mtime_str = datetime.fromtimestamp(entry.mtime).strftime("%Y-%m-%d %H:%M")
                except (OSError, OverflowError, ValueError):
                    mtime_str = ""  # 悪意ある/壊れたタイムスタンプで落とさない
            self.table.setItem(row, 3, QTableWidgetItem(mtime_str))

    def _disconnect_safely(self):
        try:
            self.sftp_manager.disconnect()
        except Exception:  # noqa: BLE001 - 終了処理は止めない
            pass

    def _shutdown(self):
        """ダイアログを閉じるときの後片付け (何度呼んでもよい)。

        ワーカーが接続・一覧取得の途中なら、その場では切断しない。
        結果を捨てるよう接続を切ってキャンセルを伝え、ワーカーが
        終わってから切断する。接続処理と disconnect() が競合して
        接続がリークしたり、破棄済みオブジェクトを触ったりしない。
        """
        if self._closed:
            return
        self._closed = True
        worker = self._worker
        self._worker = None
        self._worker_kind = None
        if worker is None:
            self._disconnect_safely()
            return
        try:
            worker.done.disconnect()
        except (RuntimeError, TypeError):
            pass
        worker.cancel()
        # 完了後に切断する受け口を用意してから保持レジストリへ渡す
        receiver = _DisconnectAfterWorker(self.sftp_manager)
        worker._disconnect_receiver = receiver  # 終了まで保持する
        worker.finished.connect(receiver.run, Qt.QueuedConnection)
        retain_worker(worker)
        if worker.isFinished():
            # 接続前に終了していた場合の取りこぼし防止 (run は冪等)
            receiver.run()

    def reject(self):
        # Esc では closeEvent が呼ばれないため、ここでも切断する
        self._shutdown()
        super().reject()

    def closeEvent(self, event):
        self._shutdown()
        event.accept()

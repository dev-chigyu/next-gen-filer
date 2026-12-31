import logging

from PySide6.QtCore import QByteArray, QSettings, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from version import __version__
from ui.app_icon import create_app_icon
from ui.disk_analyzer import get_drive_space_info
from ui.file_tools_dialog import FileToolsDialog
from core.size_worker import wait_for_retained_workers
from ui.pane_widget import PaneWidget, cleanup_temp_extract_dirs
from ui.sftp_connect_dialog import SFTPConnectDialog
from ui.tree_sidebar import TreeSidebar

BUTTON_STYLE = "font-weight: bold; padding: 6px;"

logger = logging.getLogger("NextGenFiler.main_window")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Next-Gen File Manager v{__version__}")
        self.setWindowIcon(create_app_icon())
        self.resize(1200, 800)
        self._single_pane = False  # 1ペイン表示中かどうか
        self._two_pane_sizes = None  # 2ペイン表示時のスプリッターサイズ (復元用)

        self.init_ui()
        self._restore_window_state()
        self.init_shortcuts()

    # ------------------------------------------------------------------
    # 設定の保存 / 復元 (QSettings)
    # ------------------------------------------------------------------
    @staticmethod
    def _settings() -> QSettings:
        return QSettings("KotaOkano", "NextGenFiler")

    def _restore_window_state(self):
        """前回のウィンドウ状態を復元する。

        設定値が壊れている (手作業で書き換えた・型が違う・範囲外など)
        場合でも起動を止めないよう、項目ごとに型と範囲を検証し、
        不正な項目だけを読み飛ばす。
        """
        settings = self._settings()

        geometry = settings.value("window/geometry")
        if isinstance(geometry, (QByteArray, bytes, bytearray)) and geometry:
            try:
                self.restoreGeometry(QByteArray(bytes(geometry)))
            except (TypeError, ValueError):
                logger.warning("保存されたウィンドウ位置を復元できませんでした")

        splitter_state = settings.value("window/splitter")
        if isinstance(splitter_state, (QByteArray, bytes, bytearray)) and splitter_state:
            try:
                self.splitter.restoreState(QByteArray(bytes(splitter_state)))
            except (TypeError, ValueError):
                logger.warning("保存されたペイン幅を復元できませんでした")

        two_pane_sizes = settings.value("window/two_pane_sizes", [])
        if isinstance(two_pane_sizes, (list, tuple)) and len(two_pane_sizes) == 3:
            try:
                sizes = [int(s) for s in two_pane_sizes]
            except (TypeError, ValueError):
                sizes = []
            # 0・負数・極端に大きい値は壊れた設定として捨てる
            # (bool は int の一種なので明示的に除く)
            if (
                len(sizes) == 3
                and all(0 < s <= 100_000 for s in sizes)
                and not any(isinstance(s, bool) for s in two_pane_sizes)
            ):
                self._two_pane_sizes = sizes
            else:
                self._two_pane_sizes = None

        try:
            single_pane = settings.value("window/single_pane", False, type=bool)
        except (TypeError, ValueError):
            single_pane = False
        if single_pane:
            # 1ペイン表示は常に左ペインを表示する
            try:
                self._set_single_pane(True)
            except Exception:  # noqa: BLE001 - 復元失敗で起動を止めない
                logger.exception("1ペイン表示の復元に失敗しました")

    def closeEvent(self, event):
        if self.left_pane.has_running_worker() or self.right_pane.has_running_worker():
            reply = QMessageBox.question(
                self, "終了の確認",
                "ファイル操作が実行中です。中断して終了しますか？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
        # 検索・サイズ計算などの保持中ワーカーもキャンセルして終了を待ち、
        # 実行中スレッドを残したままプロセスを終わらせない
        self.left_pane.cancel_workers_and_wait()
        self.right_pane.cancel_workers_and_wait()
        wait_for_retained_workers()
        cleanup_temp_extract_dirs()
        settings = self._settings()
        settings.setValue("window/geometry", self.saveGeometry())
        if not self._single_pane:
            # 1ペイン中は右ペイン幅0の状態なので保存しない (次回起動時に
            # ツリーが極端に狭くなる原因になる)。ツリー幅は two_pane_sizes 側に残る
            settings.setValue("window/splitter", self.splitter.saveState())
        settings.setValue("window/single_pane", self._single_pane)
        settings.remove("window/single_pane_side")  # 旧バージョンの設定値の掃除
        if self._two_pane_sizes:
            sizes = list(self._two_pane_sizes)
            sizes[0] = self.splitter.sizes()[0]  # ツリー幅の変更は反映する
            settings.setValue("window/two_pane_sizes", sizes)
        self.left_pane.save_state()
        self.right_pane.save_state()
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # UI構築
    # ------------------------------------------------------------------
    def init_ui(self):
        central_widget = QWidget()
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)

        main_layout.addLayout(self._create_button_bar())
        main_layout.addWidget(self._create_splitter())

        self.setCentralWidget(central_widget)

    def _create_button_bar(self) -> QHBoxLayout:
        """上部のツールボタン群を作成する（左寄せ）"""
        layout = QHBoxLayout()

        self.analyzer_btn = self._create_button("💾 空き容量", self.show_disk_space_info)
        self.file_tools_btn = self._create_button("🔒 ファイル暗号化/シュレッダー", self.open_file_tools)
        self.hash_btn = self._create_button(
            "🔑 ハッシュを計算",
            self.open_hash_dialog,
            tooltip="選択中のファイル1つのハッシュ値を計算して照合します",
        )
        self.sftp_btn = self._create_button(
            "🌐 SFTP接続",
            self.open_sftp_dialog,
            tooltip="リモートサーバーやNASへSFTP接続するダイアログを開きます",
        )

        self.pane_toggle_btn = self._create_button(
            "🪟 1ペイン表示",
            self.toggle_single_pane,
            tooltip="左ペインだけを表示します (Ctrl+Shift+P)",
        )
        self.pane_toggle_btn.setCheckable(True)

        for button in (self.analyzer_btn, self.file_tools_btn, self.hash_btn, self.sftp_btn, self.pane_toggle_btn):
            layout.addWidget(button)

        layout.addStretch()  # ボタンを左側に寄せる
        return layout

    @staticmethod
    def _create_button(text: str, slot, tooltip: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setStyleSheet(BUTTON_STYLE)
        if tooltip:
            button.setToolTip(tooltip)
        button.clicked.connect(slot)
        return button

    def _create_splitter(self) -> QSplitter:
        """ツリー ＋ 左右ペインのスプリッターを作成する"""
        self.splitter = QSplitter(Qt.Horizontal)

        self.tree_sidebar = TreeSidebar()
        self.tree_sidebar.setMinimumWidth(200)  # 1ペイン起動時などに極端に狭くならないように
        self.tree_sidebar.open_in_pane_signal.connect(self.handle_tree_navigation)
        self.tree_sidebar.add_favorite_signal.connect(self._add_favorite)
        self.tree_sidebar.favorite_activated.connect(self._open_favorite)
        self.tree_sidebar.tree_item_clicked.connect(self._on_tree_item_clicked)

        self.left_pane = PaneWidget()
        self.right_pane = PaneWidget()
        # F5 / F6 の宛先として、お互いを教えておく
        self.left_pane.set_opposite_pane(self.right_pane)
        self.right_pane.set_opposite_pane(self.left_pane)
        # 1ペイン表示中は F5 / F6 (反対ペインへの転送) を無効にするため
        self.left_pane.set_single_pane_checker(lambda: self._single_pane)
        self.right_pane.set_single_pane_checker(lambda: self._single_pane)
        # QSettings の保存先を分けるための ID
        self.left_pane.set_pane_id("left")
        self.right_pane.set_pane_id("right")
        # ペインの現在地が変わったらツリーの選択を連動させる
        self.left_pane.path_changed.connect(self._sync_tree_to_pane)
        self.right_pane.path_changed.connect(self._sync_tree_to_pane)
        self.left_pane.add_favorite_requested.connect(self._add_favorite)
        self.right_pane.add_favorite_requested.connect(self._add_favorite)

        self.splitter.addWidget(self.tree_sidebar)
        self.splitter.addWidget(self.left_pane)
        self.splitter.addWidget(self.right_pane)
        self.splitter.setSizes([250, 475, 475])
        # ウィンドウのリサイズ時はツリー幅を保ち、ペイン側が伸縮する
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 1)

        # 最後にフォーカスのあったペインを覚えておく（ツリーやダイアログにフォーカスが移っても迷わない）
        self._active_pane = self.left_pane
        QApplication.instance().focusChanged.connect(self._on_focus_changed)

        # 前回のタブ構成・表示設定を復元する
        self.left_pane.restore_state()
        self.right_pane.restore_state()
        self.left_pane.set_active_indicator(True)
        self.right_pane.set_active_indicator(False)
        return self.splitter

    def init_shortcuts(self):
        """キーボードショートカットの登録"""
        self.shortcut_new_tab = QShortcut(QKeySequence("Ctrl+T"), self)
        self.shortcut_new_tab.activated.connect(self.on_new_tab_triggered)

        self.shortcut_search = QShortcut(QKeySequence("Ctrl+Shift+F"), self)
        self.shortcut_search.activated.connect(self.on_search_triggered)

        self.shortcut_single_pane = QShortcut(QKeySequence("Ctrl+Shift+P"), self)
        self.shortcut_single_pane.activated.connect(self.toggle_single_pane)

    # ------------------------------------------------------------------
    # ペイン操作
    # ------------------------------------------------------------------
    def _on_focus_changed(self, _old, new):
        if new is None:
            return
        for pane in (self.left_pane, self.right_pane):
            if pane is new or pane.isAncestorOf(new):
                if self._active_pane is not pane:
                    self._active_pane = pane
                    self.left_pane.set_active_indicator(pane is self.left_pane)
                    self.right_pane.set_active_indicator(pane is self.right_pane)
                    path = pane.get_current_path()
                    if path:
                        self.tree_sidebar.select_path(path)
                return

    def _sync_tree_to_pane(self, path: str):
        """アクティブペインの現在地にツリーの選択を合わせる。"""
        if not path:
            return
        sender_pane = self.sender()
        if sender_pane is not None and sender_pane is not self._active_pane:
            return
        self.tree_sidebar.select_path(path)

    def get_active_pane(self) -> PaneWidget:
        """最後にフォーカスのあったペインを返す（最初は左ペイン）"""
        return self._active_pane

    def handle_tree_navigation(self, path: str, pane_side: str):
        """ツリーの右クリックから、指定したペインの新しいタブでフォルダを開く。

        開いたペインがそのままアクティブペインになる。
        """
        if pane_side == "left":
            target_pane = self.left_pane
        elif pane_side == "right":
            target_pane = self.right_pane
        else:
            return
        if self._single_pane and target_pane is self.right_pane:
            # 1ペイン表示は左ペイン固定なので、右ペインで開く場合は
            # 2ペイン表示に戻してから開く
            self._set_single_pane(False)
        target_pane.add_new_tab(path)
        self._activate_pane(target_pane)

    def _on_tree_item_clicked(self, path: str):
        """ツリーのフォルダがクリックされたときの処理。

        1ペイン表示中だけ、左ペインの現在のタブで即座に開く。
        2ペイン表示中は従来通りクリックでは移動しない。
        """
        if self._single_pane:
            self.left_pane.navigate_to_path(path)

    def _activate_pane(self, pane: PaneWidget):
        """指定したペインをアクティブペインにし、フォーカスを移す。"""
        if self._active_pane is not pane:
            self._active_pane = pane
            self.left_pane.set_active_indicator(pane is self.left_pane)
            self.right_pane.set_active_indicator(pane is self.right_pane)
        tab = pane.current_tab()
        if tab is not None:
            tab.view.setFocus()
        path = pane.get_current_path()
        if path:
            self.tree_sidebar.select_path(path)

    # ------------------------------------------------------------------
    # 1ペイン / 2ペイン表示の切り替え
    # ------------------------------------------------------------------
    def toggle_single_pane(self):
        """Ctrl+Shift+P / ツールバーボタン: 1ペイン表示と2ペイン表示を切り替える。"""
        self._set_single_pane(not self._single_pane)

    def _set_single_pane(self, single: bool):
        """1ペイン / 2ペイン表示を切り替える。1ペイン表示は常に左ペインを表示する。

        2ペインに戻したときは、1ペイン中に左ペインで開いていた内容が
        そのまま左ペインに残り、左ペインがアクティブになる。
        """
        if single:
            if not self._single_pane:
                sizes = self.splitter.sizes()
                if len(sizes) == 3 and sizes[1] > 0 and sizes[2] > 0:
                    self._two_pane_sizes = sizes
            self._single_pane = True
            self.right_pane.hide()
            self.left_pane.show()
            # 左ペインに残りの全幅を使わせ、空きスペースを残さない
            sizes = self.splitter.sizes()
            total = sum(sizes) or self.splitter.width()
            tree_width = sizes[0] if sizes and sizes[0] > 0 else 250
            if tree_width <= 200:
                # 起動時復元などでたたまれていたら開き直す (最小幅で200に
                # 押し上げられた場合も含む)
                tree_width = 250
            self.splitter.setSizes([tree_width, max(total - tree_width, 200), 0])
            self._activate_pane(self.left_pane)
        else:
            self._single_pane = False
            # 右ペインを表示するとスプリッターが幅を再配分してしまうため、
            # ツリー幅は表示前に控えておく
            tree_width = self.splitter.sizes()[0]
            self.left_pane.show()
            self.right_pane.show()
            self._restore_two_pane_sizes(tree_width)
            self._activate_pane(self.left_pane)
        self.pane_toggle_btn.setChecked(self._single_pane)

    def _restore_two_pane_sizes(self, tree_width: int = 0):
        """2ペイン表示に戻したとき、元の左右ペイン比率を復元する。

        ツリー幅は現在の幅 (1ペイン表示中に変更した分を含む) を保つ。
        """
        current = self.splitter.sizes()
        total = sum(current) or self.splitter.width()
        if tree_width <= 0:
            tree_width = current[0] if current and current[0] > 0 else 250
        rest = max(total - tree_width, 200)
        sizes = self._two_pane_sizes
        if sizes and len(sizes) == 3 and sizes[1] > 0 and sizes[2] > 0:
            left = rest * sizes[1] // (sizes[1] + sizes[2])
            self.splitter.setSizes([tree_width, left, rest - left])
            return
        self.splitter.setSizes([tree_width, rest // 2, rest - rest // 2])

    # ------------------------------------------------------------------
    # お気に入り
    # ------------------------------------------------------------------
    def _add_favorite(self, path: str):
        if self.tree_sidebar.add_favorite(path):
            self.get_active_pane().set_status(f"⭐ お気に入りに追加しました: {path}")
        else:
            self.get_active_pane().set_status("既にお気に入りにあります")

    def _open_favorite(self, path: str):
        pane = self.get_active_pane()
        pane.navigate_to_path(path)  # フォルダが無ければ警告が出る
        self._activate_pane(pane)

    # ------------------------------------------------------------------
    # ショートカットのハンドラ
    # ------------------------------------------------------------------
    def on_new_tab_triggered(self):
        """Ctrl+T: アクティブなペインで、現在のフォルダの新規タブを開く"""
        self.get_active_pane().open_new_tab_current_path()

    def on_search_triggered(self):
        """Ctrl+Shift+F: アクティブなペインのフォルダを基準に検索ダイアログを開く"""
        from ui.search_dialog import SearchDialog  # 遅延import（未実装でも起動できるように）

        current_path = self.get_active_pane().get_current_path()
        SearchDialog(current_path, self).exec()

    # ------------------------------------------------------------------
    # ボタンのハンドラ
    # ------------------------------------------------------------------
    def show_disk_space_info(self):
        """ドライブ容量ポップアップ"""
        QApplication.setOverrideCursor(Qt.WaitCursor)  # 切断されたドライブがあると少し待たされることがある
        try:
            drives = get_drive_space_info()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "ディスク容量アナライザー", f"ドライブ情報を取得できませんでした:\n{exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()

        if drives:
            message = "\n\n".join(
                f"📁 ドライブ: {d['path']} ({d['name']})\n"
                f"    総容量: {d['total']:.2f} GB / "
                f"使用中: {d['used']:.2f} GB ({d['percent']:.1f}%)"
                for d in drives
            )
        else:
            message = "有効なドライブが見つかりませんでした。"

        QMessageBox.information(self, "ディスク容量アナライザー", message)

    def open_file_tools(self):
        """ファイル暗号化/シュレッダーダイアログを開く"""
        FileToolsDialog(self).exec()

    def open_hash_dialog(self):
        """アクティブペインで選択中のファイルのハッシュ計算ダイアログを開く"""
        self.get_active_pane().open_hash_dialog()

    def open_sftp_dialog(self):
        """SFTP接続ダイアログを開く"""
        SFTPConnectDialog(self).exec()

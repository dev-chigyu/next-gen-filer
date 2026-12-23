import os

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QTreeView, QFileSystemModel, QMenu,
    QLabel, QListWidget, QListWidgetItem,
)
from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QSettings, Signal, Qt
from PySide6.QtGui import QCursor, QMouseEvent

from core import file_ops

class EditableFileSystemModel(QFileSystemModel):
    def flags(self, index: QModelIndex):
        default_flags = super().flags(index)
        return default_flags | Qt.ItemIsEditable


class CustomTreeView(QTreeView):
    """
    - 左クリック: フォルダの展開 / 折りたたみと選択。あわせて
      tree_item_clicked でパスを通知する (1ペイン表示中に開くかどうかは
      MainWindow 側で決める。2ペイン表示中は移動しない)
    - ダブルクリック: 名前の変更はせず、通常のツリー展開・選択のみ
    - 右クリック1回: 左右ペインの新しいタブで開く ＋ 名前の変更メニューを表示
    - Ctrl + Enter / F2: インラインリネーム開始
    """
    open_in_pane_signal = Signal(str, str)
    add_favorite_signal = Signal(str)
    tree_item_clicked = Signal(str)  # フォルダがクリックされた (パス)

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.setModel(model)
        self.setRootIndex(QModelIndex())
        
        self.setEditTriggers(QTreeView.NoEditTriggers)
        
        for i in range(1, model.columnCount()):
            self.setColumnHidden(i, True)

        # 左クリック押下時点のインデックスと展開状態 (離した時の開閉判定に使う)
        self._press_index = QPersistentModelIndex()
        self._press_expanded = False

        self.clicked.connect(self._on_item_clicked)

    def _on_item_clicked(self, index: QModelIndex):
        # フォルダの場合だけパスを通知する (ファイル項目で警告を連発させない)
        if index.isValid() and self.model().isDir(index):
            self.tree_item_clicked.emit(self.model().filePath(index))

    def edit(self, index, trigger=None, event=None):
        # ドライブ名 (ルート) は名前変更できない。F2 / Ctrl+Enter と
        # 右クリックメニューの「名前の変更」はどちらもここを通る
        if index.isValid() and file_ops.is_root(self.model().filePath(index)):
            return False
        if trigger is None:
            return super().edit(index)
        return super().edit(index, trigger, event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            index = self.indexAt(event.pos())
            self._press_index = QPersistentModelIndex(index)
            self._press_expanded = index.isValid() and self.isExpanded(index)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        super().mouseReleaseEvent(event)

        if event.button() == Qt.LeftButton:
            # 左クリックではペインを移動しない。フォルダの展開 / 折りたたみだけを行う
            index = self.indexAt(event.pos())
            press_index = QModelIndex(self._press_index)
            self._press_index = QPersistentModelIndex()
            if (
                index.isValid()
                and press_index.isValid()
                and index == press_index
                and self.model().isDir(index)
                and self.isExpanded(index) == self._press_expanded
            ):
                # 展開インジケータのクリックは押下時に既定動作で開閉済みなので、
                # 状態が変わっていない (項目本体のクリック) 場合だけここで開閉する
                if self.isExpanded(index):
                    self.collapse(index)
                else:
                    self.expand(index)
            return

        if event.button() == Qt.RightButton:
            index = self.indexAt(event.pos())
            if index.isValid():
                model = self.model()
                path = model.filePath(index)
                
                menu = QMenu(self)
                
                action_left = None
                action_right = None
                action_favorite = None
                if model.isDir(index):
                    action_left = menu.addAction("📁 左ペインで開く（新しいタブ）")
                    action_right = menu.addAction("📁 右ペインで開く（新しいタブ）")
                    action_favorite = menu.addAction("⭐ お気に入りに追加")
                    menu.addSeparator()
                
                action_rename = menu.addAction("✏️ 名前の変更 (F2 / Ctrl+Enter)")
                
                selected_action = menu.exec(QCursor.pos())
                
                if selected_action == action_left:
                    self.open_in_pane_signal.emit(path, "left")
                elif selected_action == action_right:
                    self.open_in_pane_signal.emit(path, "right")
                elif action_favorite is not None and selected_action == action_favorite:
                    self.add_favorite_signal.emit(path)
                elif selected_action == action_rename:
                    self.edit(index)

    def keyPressEvent(self, event):
        if (event.key() == Qt.Key_Return and event.modifiers() == Qt.ControlModifier) or event.key() == Qt.Key_F2:
            index = self.currentIndex()
            if index.isValid():
                self.edit(index)
                event.accept()
                return
        super().keyPressEvent(event)


class TreeSidebar(QWidget):
    """フォルダツリー＋お気に入り（ブックマーク）のサイドバー。"""

    favorite_activated = Signal(str)  # お気に入りがクリックされた (パス)

    @property
    def open_in_pane_signal(self):
        return self.tree_view.open_in_pane_signal

    @property
    def add_favorite_signal(self):
        return self.tree_view.add_favorite_signal

    @property
    def tree_item_clicked(self):
        return self.tree_view.tree_item_clicked

    def __init__(self, parent=None):
        super().__init__(parent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        # お気に入りセクション (ツリーの上)
        self.favorites_label = QLabel("⭐ お気に入り")
        self.favorites_label.setStyleSheet("font-weight: bold; padding: 2px;")
        layout.addWidget(self.favorites_label)

        self.favorites_list = QListWidget()
        self.favorites_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.favorites_list.customContextMenuRequested.connect(self._show_favorite_menu)
        self.favorites_list.itemClicked.connect(self._on_favorite_clicked)
        layout.addWidget(self.favorites_list)

        self.model = EditableFileSystemModel()
        self.model.setRootPath("")

        self.tree_view = CustomTreeView(self.model, self)

        layout.addWidget(self.tree_view)

        self._favorites = self._load_favorites()
        self._refresh_favorites_list()

    # ------------------------------------------------------------------
    # お気に入り
    # ------------------------------------------------------------------
    @staticmethod
    def _settings() -> QSettings:
        return QSettings("KotaOkano", "NextGenFiler")

    @classmethod
    def _load_favorites(cls) -> list:
        paths = cls._settings().value("favorites/paths", [])
        if isinstance(paths, str):
            paths = [paths]
        return [p for p in (paths or []) if isinstance(p, str) and p]

    def _save_favorites(self):
        self._settings().setValue("favorites/paths", self._favorites)

    @staticmethod
    def _favorite_key(path: str) -> str:
        return os.path.normcase(os.path.normpath(path))

    def favorites(self) -> list:
        return list(self._favorites)

    def add_favorite(self, path: str) -> bool:
        """お気に入りに追加する。既にあれば False (重複追加しない)。"""
        if not path:
            return False
        key = self._favorite_key(path)
        if any(self._favorite_key(p) == key for p in self._favorites):
            return False
        self._favorites.append(path)
        self._save_favorites()
        self._refresh_favorites_list()
        return True

    def remove_favorite(self, path: str):
        key = self._favorite_key(path)
        self._favorites = [p for p in self._favorites if self._favorite_key(p) != key]
        self._save_favorites()
        self._refresh_favorites_list()

    def _refresh_favorites_list(self):
        self.favorites_list.clear()
        for path in self._favorites:
            name = os.path.basename(path.rstrip("/\\")) or path
            item = QListWidgetItem(f"📁 {name}")
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.favorites_list.addItem(item)
        count = self.favorites_list.count()
        self.favorites_list.setVisible(count > 0)
        if count:
            row_height = self.favorites_list.sizeHintForRow(0)
            if row_height <= 0:
                row_height = 24
            # 最大8件分まで表示し、それ以上はリスト内スクロール
            self.favorites_list.setFixedHeight(row_height * min(count, 8) + 4)

    def _on_favorite_clicked(self, item: QListWidgetItem):
        path = item.data(Qt.UserRole)
        if path:
            self.favorite_activated.emit(path)

    def _show_favorite_menu(self, pos):
        item = self.favorites_list.itemAt(pos)
        if item is None:
            return
        path = item.data(Qt.UserRole)
        menu = QMenu(self)
        action_remove = menu.addAction("⭐ お気に入りから削除")
        if menu.exec(self.favorites_list.viewport().mapToGlobal(pos)) == action_remove:
            self.remove_favorite(path)

    def select_path(self, path: str):
        """ペインの現在地にツリーの選択を合わせる (親フォルダを展開して表示する)。"""
        index = self.model.index(path)
        if index.isValid():
            parent = index.parent()
            while parent.isValid():
                self.tree_view.expand(parent)
                parent = parent.parent()
            self.tree_view.setCurrentIndex(index)
            self.tree_view.scrollTo(index)

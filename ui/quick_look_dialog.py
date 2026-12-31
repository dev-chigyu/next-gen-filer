import os
from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QTextEdit
from PySide6.QtGui import QPixmap, QKeyEvent
from PySide6.QtCore import Qt, QUrl

from core.file_utils import decode_text_bytes

IMAGE_EXTS = ['.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp']
TEXT_EXTS = ['.txt', '.py', '.md', '.json', '.css', '.js', '.csv', '.log']
HTML_EXTS = ['.html', '.htm']


class QuickLookDialog(QDialog):
    """スペースキーで開く簡易プレビュー。画像 / テキスト / PDF / HTML に対応する。

    PDF (PySide6_Pdf) と HTML (PySide6_WebEngine) は重いので、開くときにだけ読み込む。
    ライブラリが無い環境では落とさず、未対応の案内を出す。
    """

    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.setWindowTitle(f"Quick Look - {os.path.basename(file_path)}")
        self.resize(800, 600)
        self._pdf_document = None
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self._layout = layout

        ext = os.path.splitext(self.file_path)[1].lower()

        # 画像ファイルの場合
        if ext in IMAGE_EXTS:
            label = QLabel()
            pixmap = QPixmap(self.file_path)
            label.setPixmap(pixmap.scaled(780, 580, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            label.setAlignment(Qt.AlignCenter)
            layout.addWidget(label)

        # PDF の場合
        elif ext == '.pdf':
            if not self._show_pdf():
                layout.addWidget(self._fallback_label("PDFプレビューを読み込めませんでした\n（PySide6_Pdf が必要です）"))

        # HTML の場合 (WebEngine が無ければソース表示に切り替える)
        elif ext in HTML_EXTS:
            if not self._show_html():
                layout.addWidget(self._text_view())

        # テキスト・ソースコード系の場合
        elif ext in TEXT_EXTS:
            layout.addWidget(self._text_view())

        # その他のファイルの場合
        else:
            layout.addWidget(self._fallback_label(
                f"プレビュー未対応の形式です\nファイル名: {os.path.basename(self.file_path)}\nパス: {self.file_path}"
            ))

    def _text_view(self) -> QTextEdit:
        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        try:
            with open(self.file_path, 'rb') as f:
                data = f.read(262144)  # 最大256KBまで読み込み
            if len(data) == 262144:
                # 途中で切れたマルチバイト文字で判定を誤らないよう、行の区切りまで戻す
                cut = data.rfind(b"\n", len(data) - 4096)
                if cut > 0:
                    data = data[:cut]
            # UTF-8 / Shift_JIS (CP932) のどちらでも文字化けしないよう判定して読む
            text_edit.setPlainText(decode_text_bytes(data)[:50000])
        except Exception as e:
            text_edit.setPlainText(f"ファイルを読み込めませんでした: {e}")
        return text_edit

    def _fallback_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignCenter)
        return label

    def _show_pdf(self) -> bool:
        try:
            from PySide6.QtPdf import QPdfDocument
            from PySide6.QtPdfWidgets import QPdfView
        except ImportError:
            return False
        document = QPdfDocument(self)
        document.load(self.file_path)
        if document.status() != QPdfDocument.Status.Ready:
            return False
        view = QPdfView(self)
        view.setDocument(document)
        view.setPageMode(QPdfView.PageMode.MultiPage)
        self._pdf_document = document  # ビューが使う間、破棄されないように保持する
        self._layout.addWidget(view)
        return True

    def _show_html(self) -> bool:
        try:
            from PySide6.QtWebEngineWidgets import QWebEngineView
        except ImportError:
            return False
        view = QWebEngineView(self)
        # リンクのクリックなどで外部サイトへ遷移しないよう、最初に読み込む
        # ローカルファイル以外へのナビゲーションを拒否するページを使う。
        # これはセキュリティ機能のため、ページや設定の適用に失敗した場合は
        # プレビュー自体を中止し、呼び出し側のソース表示に委ねる (fail-closed)。
        try:
            from PySide6.QtWebEngineCore import QWebEnginePage

            class _LocalOnlyPage(QWebEnginePage):
                """初期表示のローカルファイル以外への遷移を拒否する。"""

                def __init__(self, initial_url, parent=None):
                    super().__init__(parent)
                    self._initial_url = initial_url
                    self._initial_pending = True

                def acceptNavigationRequest(self, url, nav_type, is_main_frame):
                    if is_main_frame:
                        # 初回ロードは、表示対象ファイルそのものの場合だけ許可
                        if self._initial_pending and url == self._initial_url:
                            self._initial_pending = False
                            return True
                        return False
                    # サブフレーム (iframe 等) は about:blank 以外を許可しない。
                    # file / data / qrc の無条件許可は、ローカルHTMLから
                    # 別ローカルファイルを読ませる経路になるため
                    return url.scheme() == "about"

            initial_url = QUrl.fromLocalFile(os.path.abspath(self.file_path))
            view.setPage(_LocalOnlyPage(initial_url, view))
        except Exception:
            view.deleteLater()
            return False
        # ローカルHTMLのプレビュー専用: スクリプトと外部通信は無効化する
        try:
            from PySide6.QtWebEngineCore import QWebEngineSettings
            WA = QWebEngineSettings.WebAttribute
            settings = view.settings()
            settings.setAttribute(WA.JavascriptEnabled, False)
            settings.setAttribute(WA.LocalContentCanAccessRemoteUrls, False)
            # ローカルHTMLから他のローカルファイルへアクセスさせない
            settings.setAttribute(WA.LocalContentCanAccessFileUrls, False)
            settings.setAttribute(WA.PluginsEnabled, False)
        except Exception:
            view.deleteLater()
            return False
        view.setUrl(initial_url)
        self._layout.addWidget(view)
        return True

    def keyPressEvent(self, event: QKeyEvent):
        # スペースキーまたはEscキーでダイアログを閉じる
        if event.key() == Qt.Key_Space or event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

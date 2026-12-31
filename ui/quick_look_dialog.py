import os
from PySide6.QtWidgets import QDialog, QVBoxLayout, QLabel, QTextEdit
from PySide6.QtGui import QImageReader, QKeyEvent, QPixmap
from PySide6.QtCore import Qt, QUrl

from core.file_utils import decode_text_bytes

IMAGE_EXTS = ['.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp']
TEXT_EXTS = ['.txt', '.py', '.md', '.json', '.css', '.js', '.csv', '.log']
HTML_EXTS = ['.html', '.htm']

# プレビュー表示サイズと、読み込み時に確保してよいメモリの上限。
# 巨大画像をそのまま QPixmap に読むと、展開後のピクセル分だけ
# メモリを確保して固まる・落ちることがあるため、縮小して読む。
_PREVIEW_WIDTH = 780
_PREVIEW_HEIGHT = 580
# HiDPI でもぼやけないよう表示サイズの2倍までは読み込む
_MAX_DECODE_WIDTH = _PREVIEW_WIDTH * 2
_MAX_DECODE_HEIGHT = _PREVIEW_HEIGHT * 2
_MAX_IMAGE_ALLOCATION_MB = 256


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
            layout.addWidget(self._image_view())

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

    def _image_view(self) -> QLabel:
        """画像を縮小して読み込む (巨大画像でメモリを圧迫しないため)。"""
        # 上限が無効 (0) な環境では、巨大画像の展開で落ちないよう
        # Qt 既定相当の上限を入れる。既に設定済みなら触らない
        if QImageReader.allocationLimit() == 0:
            QImageReader.setAllocationLimit(_MAX_IMAGE_ALLOCATION_MB)

        reader = QImageReader(self.file_path)
        reader.setAutoTransform(True)  # EXIF の向きを反映する
        size = reader.size()
        if size.isValid() and (
            size.width() > _MAX_DECODE_WIDTH or size.height() > _MAX_DECODE_HEIGHT
        ):
            # 対応形式ではデコーダ側で縮小され、巨大画像でも
            # 全ピクセル分を確保せずに済むことが多い
            reader.setScaledSize(
                size.scaled(
                    _MAX_DECODE_WIDTH, _MAX_DECODE_HEIGHT, Qt.KeepAspectRatio
                )
            )
        image = reader.read()
        if image.isNull():
            return self._fallback_label(
                "画像を読み込めませんでした\n"
                "（大きすぎるか、対応していない形式の可能性があります）\n"
                f"ファイル名: {os.path.basename(self.file_path)}"
            )
        label = QLabel()
        pixmap = QPixmap.fromImage(image)
        label.setPixmap(
            pixmap.scaled(
                _PREVIEW_WIDTH,
                _PREVIEW_HEIGHT,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )
        label.setAlignment(Qt.AlignCenter)
        return label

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
        # ファイル名・パスに <b> 等が含まれても HTML として解釈しない
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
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

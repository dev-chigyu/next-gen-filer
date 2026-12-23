# NextGenFiler
# Copyright (c) 2026 岡野 航大 (Kota Okano) - https://github.com/dev-chigyu
# Released under the MIT License

import logging
import os
import sys
import tempfile
import threading
from logging.handlers import RotatingFileHandler

from PySide6.QtWidgets import QApplication, QMessageBox
from ui.main_window import MainWindow
from version import __version__

# Windows のタスクバーで Python のアイコンとして扱われないようにする ID
APP_USER_MODEL_ID = "KotaOkano.NextGenFiler"

LOG_FILE_NAME = "nextgenfiler.log"
_logger = None
_log_path = None
_error_dialog_shown = False


def _setup_logging():
    """ログファイルを用意する (アプリフォルダ優先、書けなければ一時フォルダ)。

    pythonw 起動では標準エラー出力が見えないため、未捕捉例外などを
    ファイルに残して後から原因を追えるようにする。
    """
    global _logger, _log_path
    logger = logging.getLogger("NextGenFiler")
    logger.setLevel(logging.INFO)
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), LOG_FILE_NAME),
        os.path.join(tempfile.gettempdir(), LOG_FILE_NAME),
    ]
    for path in candidates:
        try:
            handler = RotatingFileHandler(
                path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
        except OSError:
            continue
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
        _log_path = path
        break
    _logger = logger
    return logger


def _show_error_dialog():
    """エラー発生とログの場所を知らせる (ダイアログ自体で例外を起こさない)。"""
    global _error_dialog_shown
    if _error_dialog_shown:
        return
    try:
        if QApplication.instance() is None:
            return
        _error_dialog_shown = True
        message = "予期しないエラーが発生しました。"
        if _log_path:
            message += f"\n詳細はログファイルに記録されています:\n{_log_path}"
        QMessageBox.critical(None, "NextGenFiler エラー", message)
    except Exception:  # noqa: BLE001 - 通知に失敗してもアプリは続ける
        pass


def _handle_exception(exc_type, exc_value, exc_tb):
    """未捕捉例外をログに残し、可能ならダイアログで知らせる。"""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    try:
        if _logger is not None:
            _logger.error(
                "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
            )
    except Exception:  # noqa: BLE001
        pass
    _show_error_dialog()


def _handle_thread_exception(args):
    _handle_exception(args.exc_type, args.exc_value, args.exc_traceback)


def _set_app_user_model_id():
    """Windows: プロセスに AppUserModelID を付け、アプリアイコンで表示させる。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:  # noqa: BLE001 - 失敗しても起動は続ける
        pass


def main():
    logger = _setup_logging()
    sys.excepthook = _handle_exception
    threading.excepthook = _handle_thread_exception
    logger.info("NextGenFiler v%s starting", __version__)
    _set_app_user_model_id()
    app = QApplication(sys.argv)
    app.setOrganizationName("KotaOkano")
    app.setApplicationName("NextGenFiler")
    app.setApplicationVersion(__version__)

    from ui.app_icon import create_app_icon

    app.setWindowIcon(create_app_icon())
    window = MainWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()

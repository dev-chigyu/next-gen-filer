# NextGenFiler
# Copyright (c) 2026 岡野 航大 (Kota Okano) - https://github.com/dev-chigyu
# Released under the MIT License

# ログと例外フックを PySide6 / ui.* の import より前に用意する。
# 配布環境で Qt の DLL 読み込みや import に失敗しても、pythonw 起動で
# 無言終了せず、ログファイルに原因が残るようにするため
import logging
import os
import sys
import tempfile
import threading
import time
from logging.handlers import RotatingFileHandler

# Windows のタスクバーで Python のアイコンとして扱われないようにする ID
APP_USER_MODEL_ID = "KotaOkano.NextGenFiler"

LOG_FILE_NAME = "nextgenfiler.log"
_logger = None
_log_path = None
_error_dialog_shown_at = 0.0  # 最後にエラーダイアログを出した時刻 (monotonic)
_error_bridge = None  # メインスレッドへエラー通知を渡す橋 (QObject、起動後に設定)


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
    """エラー発生とログの場所を知らせる (メインスレッドから呼ぶこと)。

    連続する例外でダイアログが連発しないよう60秒間は抑制するが、
    一度出したら二度と出さない、ということはしない
    (2件目以降のエラーも知らせるため)。
    """
    global _error_dialog_shown_at
    now = time.monotonic()
    if now - _error_dialog_shown_at < 60:
        return
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is None:
            return
        _error_dialog_shown_at = now
        message = "予期しないエラーが発生しました。"
        if _log_path:
            message += f"\n詳細はログファイルに記録されています:\n{_log_path}"
        QMessageBox.critical(None, "NextGenFiler エラー", message)
    except Exception:  # noqa: BLE001 - 通知に失敗してもアプリは続ける
        pass


def _log_exception(exc_type, exc_value, exc_tb):
    try:
        if _logger is not None:
            _logger.error(
                "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
            )
    except Exception:  # noqa: BLE001
        pass


def _handle_exception(exc_type, exc_value, exc_tb):
    """未捕捉例外をログに残し、可能ならダイアログで知らせる。

    QThread.run() 内の未捕捉例外は threading.excepthook ではなく
    sys.excepthook にワーカースレッド上から来るため、メインスレッド
    以外から呼ばれたら GUI を直接触らず _ErrorBridge へ委譲する。
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    _log_exception(exc_type, exc_value, exc_tb)
    if threading.current_thread() is threading.main_thread():
        _show_error_dialog()
        return
    bridge = _error_bridge
    if bridge is not None:
        try:
            bridge.requested.emit()  # QueuedConnection でメインスレッドへ届く
        except Exception:  # noqa: BLE001 - 通知に失敗してもログは残っている
            pass


def _handle_thread_exception(args):
    """ワーカースレッドの未捕捉例外。GUI は直接触らずメインスレッドへ委譲する。"""
    _log_exception(args.exc_type, args.exc_value, args.exc_traceback)
    bridge = _error_bridge
    if bridge is not None:
        try:
            bridge.requested.emit()  # QueuedConnection でメインスレッドへ届く
        except Exception:  # noqa: BLE001 - 通知に失敗してもログは残っている
            pass


def _install_error_bridge():
    """スレッド例外の通知をメインスレッドで受け取る橋を用意する。"""
    global _error_bridge
    from PySide6.QtCore import QObject, Signal

    class _ErrorBridge(QObject):
        requested = Signal()

    bridge = _ErrorBridge()
    bridge.requested.connect(_show_error_dialog)
    _error_bridge = bridge
    return bridge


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
    try:
        from PySide6.QtWidgets import QApplication

        from ui.main_window import MainWindow
        from version import __version__
    except Exception:
        # import 失敗もログに残してから終了する (無言終了にしない)。
        # 再送出すると sys.excepthook でも同じトレースが記録されて
        # 二重ログになるため、ここで記録して終了コードで終わる
        logger.exception("起動に必要なモジュールの読み込みに失敗しました")
        sys.exit(1)
    logger.info("NextGenFiler v%s starting", __version__)
    _set_app_user_model_id()
    try:
        app = QApplication(sys.argv)
    except Exception:
        logger.exception("アプリケーションの初期化に失敗しました")
        sys.exit(1)
    app.setOrganizationName("KotaOkano")
    app.setApplicationName("NextGenFiler")
    app.setApplicationVersion(__version__)
    _install_error_bridge()
    # 終了経路 (ウィンドウを閉じる以外も含む) で後片付けが走るようにする。
    # 保持中ワーカーの待機はタイムアウト付きなので終了を妨げない
    try:
        from core.size_worker import wait_for_retained_workers
        from ui.pane_widget import cleanup_temp_extract_dirs

        app.aboutToQuit.connect(wait_for_retained_workers)
        app.aboutToQuit.connect(cleanup_temp_extract_dirs)
    except Exception:  # noqa: BLE001 - 登録に失敗しても起動は続ける
        logger.exception("終了時の後片付けの登録に失敗しました")

    from ui.app_icon import create_app_icon

    app.setWindowIcon(create_app_icon())
    try:
        window = MainWindow()
    except Exception:
        logger.exception("メインウィンドウの作成に失敗しました")
        sys.exit(1)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

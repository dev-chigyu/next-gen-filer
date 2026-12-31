import os
from PySide6.QtCore import QThread, Signal

# 実行中のワーカーを保持するレジストリ。親ウィジェットが先に閉じても、
# 実行中の QThread が破棄されてクラッシュしないよう、finished を
# 受け取るまでここで参照を持ち続ける
_LIVE_WORKERS: set = set()


def retain_worker(worker):
    """ワーカーを終了 (finished) まで保持し、終わったら破棄する。

    呼び出し側はシグナル接続を切ってキャンセルを指示したうえで、
    参照を手放す代わりにこれへ渡すこと。親がいる場合は切り離す
    (親の破棄に巻き込まれて実行中スレッドが消えるのを防ぐ)。
    """
    if worker is None:
        return
    worker.setParent(None)
    if worker.isFinished():
        worker.deleteLater()
        return
    _LIVE_WORKERS.add(worker)

    def _release(w=worker):
        _LIVE_WORKERS.discard(w)
        w.deleteLater()

    worker.finished.connect(_release)


def wait_for_retained_workers():
    """保持中のワーカーをキャンセルして全て終了を待つ (アプリ終了時用)。"""
    for worker in list(_LIVE_WORKERS):
        for method_name in ("cancel", "stop"):
            method = getattr(worker, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:  # noqa: BLE001 - 終了処理は止めない
                    pass
                break
    for worker in list(_LIVE_WORKERS):
        worker.wait()
        _LIVE_WORKERS.discard(worker)
        worker.deleteLater()


class FolderSizeWorker(QThread):
    # QThread 標準の finished と名前が衝突しないよう size_calculated にする
    size_calculated = Signal(str, int)  # (folder_path, total_size_bytes)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total_size = 0
        try:
            for root, dirs, files in os.walk(self.path):
                if self._cancelled:
                    return
                for f in files:
                    fp = os.path.join(root, f)
                    try:
                        if not os.path.islink(fp):
                            total_size += os.path.getsize(fp)
                    except (PermissionError, FileNotFoundError):
                        continue
        except Exception:
            pass
        if not self._cancelled:
            self.size_calculated.emit(self.path, total_size)

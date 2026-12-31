import logging
import os
import threading
import time

from PySide6.QtCore import Qt, QThread, Signal

logger = logging.getLogger("NextGenFiler.size_worker")

# 実行中のワーカーを保持するレジストリ。親ウィジェットが先に閉じても、
# 実行中の QThread が破棄されてクラッシュしないよう、finished を
# 受け取るまでここで参照を持ち続ける。複数スレッドから触られるため
# ロックで保護する
_LIVE_WORKERS: set = set()
_LIVE_WORKERS_LOCK = threading.Lock()


def retain_worker(worker):
    """ワーカーを終了 (finished) まで保持し、終わったら破棄する。

    呼び出し側はシグナル接続を切ってキャンセルを指示したうえで、
    参照を手放す代わりにこれへ渡すこと。親がいる場合は切り離す
    (親の破棄に巻き込まれて実行中スレッドが消えるのを防ぐ)。
    開始前に呼んでもよい (その場合は開始後に finished で解放される)。
    """
    if worker is None:
        return
    worker.setParent(None)
    with _LIVE_WORKERS_LOCK:
        if worker in _LIVE_WORKERS:
            return
        _LIVE_WORKERS.add(worker)

    def _release(w=worker):
        with _LIVE_WORKERS_LOCK:
            _LIVE_WORKERS.discard(w)
        w.deleteLater()

    # 先に finished へ接続してから終了済みか確認する。逆順だと、
    # 確認と接続の間に終了したワーカーの finished を取りこぼして
    # レジストリに永久に残る (TOCTOU)。finished はワーカースレッドから
    # 発火するため、解放処理はキュー接続で受け側スレッドへ回す
    worker.finished.connect(_release, Qt.QueuedConnection)
    if worker.isFinished():
        _release()


def wait_for_retained_workers(timeout_seconds: float = 5.0):
    """保持中のワーカーをキャンセルして終了を待つ (アプリ終了時用)。

    応答しない共有フォルダ等でワーカーが詰まっていてもアプリが
    終了できなくならないよう、全体で timeout_seconds 秒を上限に待つ。
    時間内に終わらなかったワーカーはログに残して終了を優先する。
    """
    deadline = time.monotonic() + timeout_seconds
    with _LIVE_WORKERS_LOCK:
        workers = list(_LIVE_WORKERS)
    for worker in workers:
        for method_name in ("cancel", "stop"):
            method = getattr(worker, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:  # noqa: BLE001 - 終了処理は止めない
                    pass
                break
    for worker in workers:
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0 or not worker.wait(remaining_ms):
            logger.warning(
                "ワーカーが時間内に終了しなかったため、終了を優先します: %r",
                worker,
            )
            continue
        with _LIVE_WORKERS_LOCK:
            _LIVE_WORKERS.discard(worker)
        worker.deleteLater()


class FolderSizeWorker(QThread):
    # QThread 標準の finished と名前が衝突しないよう size_calculated にする
    size_calculated = Signal(str, int)  # (folder_path, total_size_bytes)
    # 途中で読めない項目があり合計が不完全な場合 (path, 理由)。
    # 不完全な合計を正常値として返さないための通知
    size_failed = Signal(str, str)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total_size = 0
        incomplete = None  # 読めなかった項目の理由 (あれば合計は不完全)

        def _on_walk_error(exc: OSError) -> None:
            # 読めないサブフォルダがあると合計は不完全。黙って正常値に
            # せず、size_failed として知らせる
            nonlocal incomplete
            if incomplete is None:
                incomplete = str(exc)

        try:
            for root, dirs, files in os.walk(self.path, onerror=_on_walk_error):
                if self._cancelled:
                    return
                # ジャンクション / リンク先の実体は数えない
                isjunction = getattr(os.path, "isjunction", None)
                dirs[:] = [
                    d
                    for d in dirs
                    if not os.path.islink(os.path.join(root, d))
                    and not (isjunction and isjunction(os.path.join(root, d)))
                ]
                for f in files:
                    if self._cancelled:
                        return
                    fp = os.path.join(root, f)
                    try:
                        if not os.path.islink(fp):
                            total_size += os.path.getsize(fp)
                    except OSError as exc:
                        # 1件でも読めなければ合計は不完全。黙って
                        # 正常値として返さず、失敗として知らせる
                        if incomplete is None:
                            incomplete = str(exc)
                        continue
        except OSError as exc:
            incomplete = str(exc)
        if self._cancelled:
            return
        if incomplete is not None:
            logger.warning(
                "フォルダサイズを完全に計算できませんでした: %s (%s)",
                self.path, incomplete,
            )
            self.size_failed.emit(self.path, incomplete)
        else:
            self.size_calculated.emit(self.path, total_size)

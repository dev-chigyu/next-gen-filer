from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Optional

try:  
    from send2trash import send2trash as _send2trash
except ImportError:  # pragma: no cover - 環境による
    _send2trash = None

TRASH_AVAILABLE = _send2trash is not None

COPY_CHUNK_SIZE = 1024 * 1024  # チャンクコピーの読み書き単位 (1 MiB)

# ZIP 展開の安全上限 (いわゆる ZIP 爆弾対策)。上限を超える ZIP は、UI 側で
# 警告ダイアログを出してユーザーが了承した場合だけ展開できる
# (allow_oversize=True)。空き容量のチェックと、展開中に実際に書き出した
# バイト数の監視は、了承後も常に有効。
MAX_ZIP_ENTRIES = 100_000  # 警告なしで展開できる ZIP 内の項目数の上限
MAX_ZIP_FILE_SIZE = 32 * 1024 ** 3  # 警告なしで展開できる 1 項目あたりの展開後サイズの上限 (32 GiB)
MAX_ZIP_TOTAL_SIZE = 100 * 1024 ** 3  # 警告なしで展開できる ZIP 全体の展開後サイズの上限 (100 GiB)
# 膨張率 (展開後合計 ÷ ZIP 自体のサイズ) がこれ以上で、かつ展開後合計が
# 下のサイズを超える場合は、ZIP 爆弾の疑いとして警告する
WARN_ZIP_RATIO = 1000
WARN_ZIP_RATIO_TOTAL_SIZE = 10 * 1024 ** 3  # 10 GiB

# 警告理由のコード (evaluate_zip_archive / evaluate_zip_entry が返す)
ZIP_WARN_RATIO = "ratio"          # 膨張率が異常に大きい
ZIP_WARN_ENTRIES = "entries"      # 項目数が多い
ZIP_WARN_TOTAL = "total"          # 展開後合計が大きい
ZIP_WARN_FILE_SIZE = "file_size"  # 1 項目の展開後サイズが大きい
ZIP_WARN_FREE_SPACE = "free_space"  # 展開先の空き容量が足りない


class OperationCancelled(Exception):
    """コピー / 移動が途中でキャンセルされた (宛先に中途半端なファイルは残らない)"""


class ItemSkipped(Exception):
    """名前の衝突などで、この項目をスキップする (失敗ではない)"""


# 名前の衝突時のポリシー (copy_item / move_item の on_conflict)
CONFLICT_RENAME = "rename"        # 両方残す: "name (2).ext" のように別名にする (既定)
CONFLICT_OVERWRITE = "overwrite"  # 既存の項目を置き換える
CONFLICT_SKIP = "skip"            # この項目をスキップする
CONFLICT_MERGE = "merge"          # フォルダ同士は中身を統合する (それ以外は置き換え)

# ZIP 展開で同名の既存項目がある場合の扱い (extract_zip の on_conflict)
ZIP_CONFLICT_SKIP = "skip"            # 既存項目を残し、その項目を展開しない (既定・安全側)
ZIP_CONFLICT_OVERWRITE = "overwrite"  # 既存項目を置き換える (UI で確認済みの場合用)


@dataclass
class OperationResult:

    succeeded: list = field(default_factory=list)  # 成功した項目（宛先、または対象パス）
    failed: list = field(default_factory=list)  # (パス, 理由) のタプル
    skipped: list = field(default_factory=list)  # スキップした項目（失敗ではない）
    cancelled: bool = False

    @property
    def success_count(self) -> int:
        return len(self.succeeded)


# ----------------------------------------------------------------------
# パスのヘルパー
# ----------------------------------------------------------------------
def is_root(path: str) -> bool:
    """ドライブ直下（C:\\ や /）かどうか"""
    norm = os.path.normpath(path)
    return os.path.dirname(norm) == norm


def _name_of(path: str) -> str:
    return os.path.basename(os.path.normpath(path))


def _is_inside(path: str, parent: str) -> bool:
    """path が parent と同じ、または parent の内側にあるか"""
    parent_abs = os.path.normcase(os.path.abspath(parent))
    path_abs = os.path.normcase(os.path.abspath(path))
    try:
        return os.path.commonpath([parent_abs, path_abs]) == parent_abs
    except ValueError:  # ドライブが異なる
        return False


def _same_dir(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _require_exists(path: str) -> None:
    if not os.path.lexists(path):
        raise FileNotFoundError(f"見つかりません: {path}")


def unique_path(path: str) -> str:
    """既存の項目と衝突しないパスを返す（"name (2).ext", "name (3).ext", ...）"""
    if not os.path.lexists(path):
        return path
    if os.path.isdir(path):
        base, ext = path, ""
    else:
        base, ext = os.path.splitext(path)
    n = 2
    while True:
        candidate = f"{base} ({n}){ext}"
        if not os.path.lexists(candidate):
            return candidate
        n += 1


def format_size(size: int) -> str:
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.2f} KB"
    return f"{size} bytes"


# ----------------------------------------------------------------------
# 単一項目の操作
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# 新規作成
# ----------------------------------------------------------------------
_INVALID_NAME_CHARS = set('\\/:*?"<>|')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}


def validate_item_name(name: str) -> str:
    """新規作成用の名前を検証し、整えた名前を返す。使えない名前は ValueError。"""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("名前が空です")
    if len(cleaned) > 255:
        raise ValueError("名前が長すぎます (255文字まで)")
    if cleaned in (".", ".."):
        raise ValueError(f"その名前は使えません: {name}")
    if any(c in _INVALID_NAME_CHARS or ord(c) < 32 for c in cleaned):
        raise ValueError('名前に \\ / : * ? " < > | は使えません')
    if cleaned.endswith("."):
        raise ValueError("名前の末尾にドットは使えません")
    if cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        raise ValueError(f"その名前は予約されているため使えません: {cleaned}")
    return cleaned


def create_folder(dest_dir: str, name: str = "新しいフォルダ") -> str:
    """dest_dir の中に空のフォルダを作り、そのパスを返す。同名があれば別名にする。"""
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"作成先のフォルダが見つかりません: {dest_dir}")
    path = unique_path(os.path.join(dest_dir, validate_item_name(name)))
    os.mkdir(path)
    return path


def create_text_file(dest_dir: str, name: str = "新しいテキストファイル.txt") -> str:
    """dest_dir の中に空のテキストファイルを作り、そのパスを返す。同名があれば別名にする。"""
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"作成先のフォルダが見つかりません: {dest_dir}")
    path = unique_path(os.path.join(dest_dir, validate_item_name(name)))
    with open(path, "x", encoding="utf-8"):
        pass
    return path


class BatchRenameError(Exception):
    """一括リネームが途中で失敗した (ロールバックを試みた後の状態を持つ)。

    rollback_failures は元の名前に戻し切れなかった項目の一覧で、
    (現在のパス, 元のパス, 理由) のタプル。空なら全項目が元に戻っている。
    """

    def __init__(self, message: str, rollback_failures: Optional[list] = None):
        super().__init__(message)
        self.rollback_failures = rollback_failures or []


def batch_rename(pairs: list, rename_func=None) -> list:
    """(旧パス, 新パス) のリストを一括リネームし、成功した (旧, 新) を返す。

    名前の入れ替え・連鎖 (a→b, b→c) に対応するため、全件を一時名へ
    退避してから本名にする。途中で1件でも失敗したら、リネーム済みの
    項目も一時名のままの項目も、すべて元の名前に戻すロールバックを行う。
    戻し切れなかった項目がある場合は BatchRenameError.rollback_failures に
    (現在のパス, 元のパス, 理由) を入れて送出する。

    旧パスと新パスが同じ項目は無視する。検証 (名前の妥当性・重複・
    既存項目との衝突) は呼び出し側で行う前提だが、既存項目を黙って
    上書きしないよう、退避対象でない既存パスへのリネームはここでも弾く。
    rename_func はテスト用の差し替え口 (既定は os.rename)。
    """
    rename = rename_func or os.rename
    targets = [(old, new) for old, new in pairs if old != new]
    if not targets:
        return []

    sources = {os.path.normcase(os.path.abspath(old)) for old, _new in targets}
    seen_targets = set()
    for old, new in targets:
        _require_exists(old)
        key = os.path.normcase(os.path.abspath(new))
        if key in seen_targets:
            raise BatchRenameError(f"変更後の名前が重複しています: {new}")
        seen_targets.add(key)
        if os.path.lexists(new) and key not in sources:
            raise BatchRenameError(f"同じ名前の項目が既にあります: {new}")

    # フェーズ1: 全件を一時名へ退避する
    temp_paths = {}  # 旧パス -> 一時パス
    current = {}     # 旧パス -> 現在のパス (退避済みは一時パス、本名化後は新パス)
    try:
        for idx, (old, _new) in enumerate(targets):
            dir_name = os.path.dirname(os.path.abspath(old))
            temp = os.path.join(dir_name, f".ngf-rename-{os.getpid()}-{idx}.tmp")
            n = 1
            while os.path.lexists(temp):
                temp = os.path.join(
                    dir_name, f".ngf-rename-{os.getpid()}-{idx}-{n}.tmp"
                )
                n += 1
            rename(old, temp)
            temp_paths[old] = temp
            current[old] = temp
        # フェーズ2: 一時名から本名へ
        for old, new in targets:
            rename(temp_paths[old], new)
            current[old] = new
    except Exception as exc:
        failures = _rollback_batch_rename(targets, temp_paths, current, rename)
        raise BatchRenameError(
            f"一括リネームに失敗しました: {exc}", rollback_failures=failures
        ) from exc
    return targets


def _rollback_batch_rename(targets: list, temp_paths: dict, current: dict, rename) -> list:
    """batch_rename の失敗時に全項目を元の名前へ戻す。

    本名化済みの項目はまず自分の一時名へ戻してから旧パスへ戻す
    (本名が別の項目の旧パスと重なっている入れ替え・連鎖でも衝突しない)。
    戻せなかった項目は (現在のパス, 元のパス, 理由) のリストで返す。
    """
    failures = []
    # 1) 本名化済み -> 一時名 (一時パスはフェーズ2で空いている)
    for old, new in targets:
        if current.get(old) == new:
            try:
                rename(new, temp_paths[old])
                current[old] = temp_paths[old]
            except OSError as exc:
                failures.append((new, old, str(exc)))
    # 2) 一時名 -> 旧パス
    for old, _new in targets:
        cur = current.get(old)
        if cur is None or cur == old:
            continue  # 未退避 (元のまま) か、1) で戻せなかった項目
        try:
            rename(cur, old)
            current[old] = old
        except OSError as exc:
            failures.append((cur, old, str(exc)))
    return failures


# ----------------------------------------------------------------------
# チャンクコピー (進捗・キャンセル対応)
# ----------------------------------------------------------------------
ProgressCallback = Callable[[int, int], None]  # (処理済みバイト数, 全体バイト数)
CancelCallback = Callable[[], bool]


def _check_cancelled(is_cancelled: Optional[CancelCallback]) -> None:
    if is_cancelled is not None and is_cancelled():
        raise OperationCancelled("キャンセルされました")


def _on_rmtree_error(func, path, _exc_info) -> None:
    """rmtree のエラーハンドラ: 読み取り専用属性を外して再試行する (主に Windows)。"""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _rmtree(path: str) -> None:
    """読み取り専用ファイルが混ざっていても止まらない shutil.rmtree。"""
    try:
        shutil.rmtree(path, onexc=_on_rmtree_error)
    except TypeError:  # Python 3.11 以前は onexc が無い
        shutil.rmtree(path, onerror=_on_rmtree_error)


def _remove_file(path: str) -> None:
    """読み取り専用ファイルでも消せる os.remove。"""
    try:
        os.remove(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.remove(path)


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ----------------------------------------------------------------------
# NTFS の付随データ (名前付きデータストリーム / ADS)
# ----------------------------------------------------------------------
def list_named_streams(path: str) -> list:
    """ファイルの名前付きデータストリーム名 (":名前:$DATA") のリストを返す。

    Windows (NTFS) 以外では常に空リスト。本体のストリーム ("::$DATA") は含めない。
    ストリームに対応していないファイルシステムでも空リストを返す。
    """
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class _FindStreamData(ctypes.Structure):
        _fields_ = [
            ("StreamSize", ctypes.c_longlong),
            ("cStreamName", wintypes.WCHAR * 296),  # MAX_PATH + 36
        ]

    # use_last_error=True で読み込まないと ctypes.get_last_error() が
    # FindFirstStreamW の実際のエラーコードを返さない
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.FindFirstStreamW.restype = wintypes.HANDLE
    kernel32.FindFirstStreamW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(_FindStreamData), wintypes.DWORD,
    ]
    kernel32.FindNextStreamW.restype = wintypes.BOOL
    kernel32.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FindStreamData)]
    kernel32.FindClose.argtypes = [wintypes.HANDLE]

    data = _FindStreamData()
    handle = kernel32.FindFirstStreamW(path, 0, ctypes.byref(data), 0)
    if handle == wintypes.HANDLE(-1).value or handle is None:
        error = ctypes.get_last_error()
        # 38 = ERROR_HANDLE_EOF (ストリーム無し)、1 / 50 = 未対応ファイルシステム
        if error in (1, 38, 50):
            return []
        raise OSError(error, f"付随データを確認できませんでした: {path}")
    names = []
    try:
        while True:
            name = data.cStreamName
            if name and name != "::$DATA":
                names.append(name)
            if not kernel32.FindNextStreamW(handle, ctypes.byref(data)):
                break
    finally:
        kernel32.FindClose(handle)
    return names


def _copy_named_streams(src: str, dest: str) -> None:
    """src の名前付きデータストリームを dest へコピーする (Windows のみ実働)。

    保持できない場合は黙って落とさず OSError にする。呼び出し側は一時ファイル
    へのコピー中なので、失敗しても既存の宛先と移動元は無事に残る。
    """
    for name in list_named_streams(src):
        try:
            with open(src + name, "rb") as inp, open(dest + name, "wb") as out:
                shutil.copyfileobj(inp, out, COPY_CHUNK_SIZE)
        except OSError as exc:
            raise OSError(
                "ファイルの付随データをコピーできませんでした"
                f"（移動先が対応していない可能性があります）: {src}"
            ) from exc


def find_items_with_named_streams(paths) -> list:
    """paths (フォルダは再帰) の中で付随データを持つファイルのリストを返す。

    Windows 以外では常に空リスト。移動前に UI が確認を出すために使う。
    """
    if os.name != "nt":
        return []
    found = []
    for path in paths:
        if os.path.isdir(path) and not os.path.islink(path):
            candidates = (
                os.path.join(dirpath, name)
                for dirpath, _dirs, files in os.walk(path)
                for name in files
            )
        else:
            candidates = iter([path])
        for candidate in candidates:
            try:
                if list_named_streams(candidate):
                    found.append(candidate)
            except OSError:
                continue
    return found


def _staging_path(dest_dir: str) -> str:
    """dest_dir 内でまだ存在しない一時パスを返す (差し替え前の置き場所)。"""
    fd, path = tempfile.mkstemp(dir=dest_dir, prefix=".ngf-stage-")
    os.close(fd)
    os.remove(path)
    return path


def _remove_any(path: str) -> None:
    """ファイル / フォルダ / リンクを消す。無ければ何もしない。"""
    if not os.path.lexists(path):
        return
    if os.path.isdir(path) and not os.path.islink(path):
        _rmtree(path)
    else:
        _remove_file(path)


def _swap_into_place(staged: str, dest: str) -> None:
    """完成した staged を dest の位置へ差し替える。

    既存の dest がある場合は先に退避し、差し替えに失敗したら退避を戻す。
    成功したら退避した旧 dest を消す。つまり、どの時点で失敗しても
    既存の dest が消えたままにはならない。
    """
    if not os.path.lexists(dest):
        os.rename(staged, dest)
        return
    backup = _staging_path(os.path.dirname(os.path.abspath(dest)))
    os.rename(dest, backup)
    try:
        os.rename(staged, dest)
    except BaseException:
        try:
            os.rename(backup, dest)
        except OSError:
            pass  # 戻せない場合は退避が残る (データ自体は消えていない)
        raise
    try:
        _remove_any(backup)
    except OSError:
        pass  # 差し替え自体は完了。旧項目の残骸は手動で消せる


def _copy_file_chunked(
    src: str,
    dest: str,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
    done_offset: int = 0,
    total_override: Optional[int] = None,
) -> None:
    """src を dest へチャンクコピーする。一時ファイルに書いて、成功したときだけ dest にする。

    progress には (done_offset + 処理済み, total_override or ファイルサイズ) を渡す
    (フォルダコピー全体での累計進捗に使うためのオフセット)。
    キャンセル・失敗時は一時ファイルを消し、dest は作られない。
    """
    total = total_override if total_override is not None else os.path.getsize(src)
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(dest)), prefix=".ngf-", suffix=".tmp")
    done = 0
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            while True:
                _check_cancelled(is_cancelled)
                chunk = inp.read(COPY_CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done_offset + done, total)
            out.flush()
            os.fsync(out.fileno())
        # 付随データを先にコピーする。copystat を先にすると、読み取り専用の
        # 元ファイルでは属性が移った時点で一時ファイルが書き込み不可になり、
        # 付随データのコピーが PermissionError で失敗してしまう
        _copy_named_streams(src, tmp_path)
        shutil.copystat(src, tmp_path)
        os.replace(tmp_path, dest)
    except BaseException:
        _remove_quietly(tmp_path)
        raise
    if progress is not None and done == 0:
        progress(done_offset, total)


def _folder_total_size(root: str) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            fp = os.path.join(dirpath, name)
            if not os.path.islink(fp):
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    return total


def _copy_tree_chunked(
    src: str,
    dest: str,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
    merge: bool = False,
) -> None:
    """フォルダをチャンクコピーする。失敗・キャンセル時は作りかけの dest を丸ごと消す。

    merge=True のときは既存の dest の中へ統合し、失敗しても既存の dest は消さない
    (中のファイルは _copy_file_chunked の os.replace で自然に上書きされる)。
    """
    total = _folder_total_size(src)
    done = 0
    try:
        for dirpath, dirs, files in os.walk(src):
            rel = os.path.relpath(dirpath, src)
            target_dir = dest if rel == "." else os.path.join(dest, rel)
            os.makedirs(target_dir, exist_ok=True)
            for d in list(dirs):
                full = os.path.join(dirpath, d)
                if os.path.islink(full):  # フォルダへのリンクはリンクとして複製する
                    link_dest = os.path.join(target_dir, d)
                    if os.path.lexists(link_dest):
                        if not merge:
                            continue
                        if os.path.isdir(link_dest) and not os.path.islink(link_dest):
                            dirs.remove(d)  # 実フォルダが既にあるならそちらを残す
                            continue
                        _remove_file(link_dest)
                    os.symlink(os.readlink(full), link_dest)
                    dirs.remove(d)
            for name in files:
                _check_cancelled(is_cancelled)
                full = os.path.join(dirpath, name)
                target = os.path.join(target_dir, name)
                if os.path.islink(full):
                    if merge and os.path.lexists(target):
                        if os.path.isdir(target) and not os.path.islink(target):
                            _rmtree(target)
                        else:
                            _remove_file(target)
                    os.symlink(os.readlink(full), target)
                    continue
                size = os.path.getsize(full)
                _copy_file_chunked(full, target, progress, is_cancelled, done, total)
                done += size
        shutil.copystat(src, dest)
    except BaseException:
        if not merge:
            try:
                _rmtree(dest)
            except OSError:
                pass
        raise
    if progress is not None and total == 0:
        progress(0, 0)


def folder_total_size(root: str) -> int:
    """フォルダ内の全ファイルの合計サイズを返す (リンク先の実体は数えない)。"""
    return _folder_total_size(root)


def _resolve_dest(src: str, dest_dir: str, on_conflict: str):
    """コピー / 移動先のパスを決める。(宛先パス, フォルダマージか) を返す。

    衝突時に on_conflict が "skip" なら ItemSkipped を送出する。
    自分自身へのコピー (同じフォルダへのコピー) は常に別名にする。
    """
    dest = os.path.join(dest_dir, _name_of(src))
    if os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(src)):
        return unique_path(dest), False
    if not os.path.lexists(dest):
        return dest, False
    if on_conflict == CONFLICT_SKIP:
        raise ItemSkipped(f"同名の項目が既にあります: {_name_of(src)}")
    if (
        on_conflict == CONFLICT_MERGE
        and os.path.isdir(src)
        and not os.path.islink(src)
        and os.path.isdir(dest)
        and not os.path.islink(dest)
    ):
        return dest, True
    if on_conflict in (CONFLICT_OVERWRITE, CONFLICT_MERGE):
        # マージできない組み合わせ (ファイル同士・種類が違う) は置き換えとして扱う。
        # ここでは既存の dest を消さない。コピーが完成してから _swap_into_place
        # で差し替えるので、中断・失敗しても既存の dest が残る。
        return dest, False
    return unique_path(dest), False


def copy_item(
    src: str,
    dest_dir: str,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
    on_conflict: str = CONFLICT_RENAME,
) -> str:
    """src を dest_dir の中へコピーし、コピー先のパスを返す。

    同名の項目がある場合の扱いは on_conflict で選ぶ (既定は別名にして両方残す)。
    "skip" のときは ItemSkipped を送出する。
    progress / is_cancelled を渡すと、大きなファイルでも進捗報告と途中キャンセルができる。
    """
    _require_exists(src)
    name = _name_of(src)
    if not name:
        raise ValueError("ドライブ全体はコピーできません")
    if os.path.isdir(src) and _is_inside(dest_dir, src):
        raise ValueError("フォルダを自分自身の中にはコピーできません")

    dest, merging = _resolve_dest(src, dest_dir, on_conflict)
    if merging:
        # フォルダ統合は既存の dest の中へ直接コピーする (中のファイルは
        # 一時ファイル経由で1つずつ原子的に置き換わる)
        _copy_tree_chunked(src, dest, progress, is_cancelled, merge=True)
        return dest
    # 一時領域へコピーを完成させてから差し替える。中断・失敗時は
    # 既存の dest (置換対象) がそのまま残る
    staged = _staging_path(dest_dir)
    try:
        if os.path.isdir(src) and not os.path.islink(src):
            _copy_tree_chunked(src, staged, progress, is_cancelled)
        elif os.path.islink(src):
            shutil.copy2(src, staged, follow_symlinks=False)
        else:
            _copy_file_chunked(src, staged, progress, is_cancelled)
    except BaseException:
        try:
            _remove_any(staged)
        except OSError:
            pass
        raise
    _swap_into_place(staged, dest)
    return dest


def move_item(
    src: str,
    dest_dir: str,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
    on_conflict: str = CONFLICT_RENAME,
) -> str:
    """src を dest_dir の中へ移動し、移動先のパスを返す。

    同名の項目がある場合の扱いは on_conflict で選ぶ (既定は別名にして両方残す)。
    "skip" のときと、同じフォルダへの移動 (何も起きない) のときは
    ItemSkipped を送出する (成功として数えないため)。

    同じドライブ内は名前の変更だけで済ませ、別ドライブ間はチャンクコピー + 削除で
    進捗報告と途中キャンセルに対応する (キャンセル時は src がそのまま残る)。
    """
    _require_exists(src)
    if is_root(src):
        raise ValueError("ドライブ全体は移動できません")
    if _same_dir(os.path.dirname(os.path.abspath(src)), dest_dir):
        raise ItemSkipped("同じフォルダへの移動のためスキップしました")
    if os.path.isdir(src) and _is_inside(dest_dir, src):
        raise ValueError("フォルダを自分自身の中には移動できません")

    dest, merging = _resolve_dest(src, dest_dir, on_conflict)
    try:
        same_device = os.stat(src).st_dev == os.stat(dest_dir).st_dev
    except OSError:
        same_device = False
    if merging:
        # フォルダ統合は既存の dest の中へ直接コピーしてから元を消す
        _copy_tree_chunked(src, dest, progress, is_cancelled, merge=True)
        _rmtree(src)
        return dest
    if same_device:
        # 名前の付け替えだけ。置換対象がある場合は退避してから差し替えるので、
        # 失敗しても既存の dest と移動元の両方が残る
        _check_cancelled(is_cancelled)
        _swap_into_place(src, dest)
        return dest

    # 別ドライブ間: 一時領域へコピーを完成させ、差し替えてから元を消す。
    # 中断・失敗時は既存の dest も移動元もそのまま残る
    staged = _staging_path(dest_dir)
    try:
        if os.path.isdir(src) and not os.path.islink(src):
            _copy_tree_chunked(src, staged, progress, is_cancelled)
        elif os.path.islink(src):
            shutil.copy2(src, staged, follow_symlinks=False)
        else:
            _copy_file_chunked(src, staged, progress, is_cancelled)
    except BaseException:
        try:
            _remove_any(staged)
        except OSError:
            pass
        raise
    _swap_into_place(staged, dest)
    _remove_any(src)
    return dest


def delete_item(path: str, permanent: bool = False) -> None:
    """path を削除する。permanent=False ならごみ箱へ（send2trash が必要）。"""
    _require_exists(path)
    if is_root(path):
        raise ValueError("ドライブ全体は削除できません")

    if not permanent:
        if _send2trash is None:
            raise RuntimeError("send2trash が未インストールのため、ごみ箱へ移動できません")
        _send2trash(os.path.normpath(path))
        return

    if os.path.isdir(path) and not os.path.islink(path):
        _rmtree(path)
    else:
        _remove_file(path)


# ----------------------------------------------------------------------
# 一括実行
# ----------------------------------------------------------------------
def _describe_error(exc: Exception) -> str:
    return str(exc) or type(exc).__name__


def run_batch(
    paths,
    action: Callable[[str], Optional[str]],
    progress: Optional[Callable[[int, int, str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> OperationResult:
    """paths の各項目に action を適用する。1件が失敗しても残りは続行し、結果を集めて返す。

    progress(index, total, name) は各項目の処理前に呼ばれる。
    is_cancelled() が True を返したら、次の項目に進まずに中断する。
    """
    paths = list(paths)
    total = len(paths)
    result = OperationResult()

    for index, path in enumerate(paths):
        if is_cancelled is not None and is_cancelled():
            result.cancelled = True
            break
        if progress is not None:
            progress(index, total, os.path.basename(os.path.normpath(path)) or path)
        try:
            outcome = action(path)
        except OperationCancelled:
            result.cancelled = True
            break
        except ItemSkipped:
            result.skipped.append(path)
        except Exception as exc:  # noqa: BLE001 - 1件の失敗で全体を止めない
            result.failed.append((path, _describe_error(exc)))
        else:
            result.succeeded.append(outcome or path)

    return result


# ----------------------------------------------------------------------
# ZIP 圧縮 / 展開
# ----------------------------------------------------------------------
def create_zip(
    paths,
    dest_dir: str,
    archive_name: Optional[str] = None,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> str:
    """paths (ファイル / フォルダのリスト) を dest_dir 内の ZIP に圧縮し、そのパスを返す。

    フォルダはフォルダ名を先頭に含めて再帰的に格納する。同名の ZIP があれば別名にする。
    キャンセル・失敗時は作りかけの ZIP を消す (宛先に中途半端なファイルは残らない)。
    """
    paths = list(paths)
    if not paths:
        raise ValueError("圧縮する項目がありません")
    for p in paths:
        _require_exists(p)
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"作成先のフォルダが見つかりません: {dest_dir}")

    if archive_name is None:
        first = _name_of(paths[0])
        stem = os.path.splitext(first)[0] if len(paths) == 1 and os.path.isfile(paths[0]) else first
        archive_name = f"{stem or 'archive'}.zip"
    elif not archive_name.lower().endswith(".zip"):
        archive_name += ".zip"
    dest = unique_path(os.path.join(dest_dir, archive_name))

    entries = []  # (実パス, ZIP 内の名前)
    total = 0
    for p in paths:
        parent = os.path.dirname(os.path.abspath(p))
        if os.path.isdir(p) and not os.path.islink(p):
            for dirpath, dirs, files in os.walk(p):
                dirs.sort()
                for name in sorted(files):
                    full = os.path.join(dirpath, name)
                    if os.path.islink(full):
                        continue  # リンクは実体をたどらず格納しない
                    entries.append((full, os.path.relpath(full, parent)))
                    try:
                        total += os.path.getsize(full)
                    except OSError:
                        pass
        else:
            entries.append((p, _name_of(p)))
            try:
                total += os.path.getsize(p)
            except OSError:
                pass

    done = 0
    try:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
            for full, arcname in entries:
                _check_cancelled(is_cancelled)
                zf.write(full, arcname)
                try:
                    done += os.path.getsize(full)
                except OSError:
                    pass
                if progress is not None:
                    progress(done, total)
    except BaseException:
        _remove_quietly(dest)
        raise
    if progress is not None and total == 0:
        progress(0, 0)
    return dest


def _realpath_inside(path: str, real_parent: str) -> bool:
    """path の実パス (シンボリックリンク解決後) が real_parent の内側にあるか。

    real_parent は呼び出し側で os.path.realpath 済みの前提。展開先自体が
    シンボリックリンクやジャンクション経由のパスでも正しく判定でき、
    逆に展開先の中にあるリンクを経由して外へ出るパスは検出できる。
    """
    real = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([real_parent, real]) == real_parent
    except ValueError:  # ドライブが異なる
        return False


@dataclass
class ZipAssessment:
    """ZIP を展開する前の評価結果 (evaluate_zip_archive / evaluate_zip_entry)。

    reasons が空でなければ、UI 側で警告ダイアログを出す想定。
    """

    archive: str          # ZIP ファイルのパス
    display_name: str     # ダイアログ等に出す名前 (単一項目の場合はその項目名)
    archive_size: int     # ZIP 自体のサイズ (単一項目の場合は圧縮後サイズ)
    entry_count: int      # 項目数 (単一項目の場合は 1)
    total_size: int       # 展開後合計サイズ (単一項目の場合はその項目のサイズ)
    largest_name: str     # 一番大きい項目の名前 (無ければ空文字)
    largest_size: int     # 一番大きい項目の展開後サイズ
    ratio: float          # 膨張率 (展開後合計 ÷ archive_size)
    reasons: list = field(default_factory=list)  # 警告理由コードのリスト
    free_space: Optional[int] = None  # 展開先の空き容量 (未指定なら None)

    @property
    def needs_warning(self) -> bool:
        return bool(self.reasons)

    @property
    def exceeds_free_space(self) -> bool:
        return ZIP_WARN_FREE_SPACE in self.reasons


def evaluate_zip_archive(archive: str, dest_dir: Optional[str] = None) -> ZipAssessment:
    """ZIP の中央ディレクトリだけを読んで、展開前の警告要否を評価する。

    展開はしない。dest_dir を渡すと空き容量不足も警告理由に含める。
    通常の ZIP では reasons が空になり、警告なしで展開できる。
    """
    _require_exists(archive)
    archive_size = os.path.getsize(archive)
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
    total = sum(info.file_size for info in infos)
    largest = max(infos, key=lambda info: info.file_size, default=None)
    ratio = total / archive_size if archive_size > 0 else 0.0
    reasons = []
    if ratio >= WARN_ZIP_RATIO and total > WARN_ZIP_RATIO_TOTAL_SIZE:
        reasons.append(ZIP_WARN_RATIO)
    if len(infos) > MAX_ZIP_ENTRIES:
        reasons.append(ZIP_WARN_ENTRIES)
    if total > MAX_ZIP_TOTAL_SIZE:
        reasons.append(ZIP_WARN_TOTAL)
    if largest is not None and largest.file_size > MAX_ZIP_FILE_SIZE:
        reasons.append(ZIP_WARN_FILE_SIZE)
    free_space = None
    if dest_dir is not None:
        free_space = shutil.disk_usage(dest_dir).free
        if total > free_space:
            reasons.append(ZIP_WARN_FREE_SPACE)
    return ZipAssessment(
        archive=archive,
        display_name=os.path.basename(archive),
        archive_size=archive_size,
        entry_count=len(infos),
        total_size=total,
        largest_name=largest.filename if largest is not None else "",
        largest_size=largest.file_size if largest is not None else 0,
        ratio=ratio,
        reasons=reasons,
        free_space=free_space,
    )


def evaluate_zip_entry(
    archive: str, inner_path: str, dest_dir: Optional[str] = None
) -> ZipAssessment:
    """ZIP 内の1項目だけを展開する場合の警告要否を評価する (展開はしない)。

    項目の展開後サイズが上限 (MAX_ZIP_FILE_SIZE) を超える場合と、
    dest_dir の空き容量を超える場合に警告理由が付く。
    項目が見つからない場合は FileNotFoundError。
    """
    _require_exists(archive)
    parts = _zip_entry_parts(inner_path)
    if not parts:
        raise ValueError(f"不正な ZIP 内パスです: {inner_path}")
    wanted = "/".join(parts)
    with zipfile.ZipFile(archive) as zf:
        info = None
        for candidate in zf.infolist():
            if not candidate.is_dir() and "/".join(_zip_entry_parts(candidate.filename)) == wanted:
                info = candidate
                break
    if info is None:
        raise FileNotFoundError(f"ZIP 内に見つかりません: {inner_path}")
    reasons = []
    if info.file_size > MAX_ZIP_FILE_SIZE:
        reasons.append(ZIP_WARN_FILE_SIZE)
    free_space = None
    if dest_dir is not None:
        free_space = shutil.disk_usage(dest_dir).free
        if info.file_size > free_space:
            reasons.append(ZIP_WARN_FREE_SPACE)
    return ZipAssessment(
        archive=archive,
        display_name=parts[-1],
        archive_size=info.compress_size,
        entry_count=1,
        total_size=info.file_size,
        largest_name=info.filename,
        largest_size=info.file_size,
        ratio=info.file_size / info.compress_size if info.compress_size > 0 else 0.0,
        reasons=reasons,
        free_space=free_space,
    )


def _check_zip_extract_limits(infos: list, dest_dir: str, allow_oversize: bool = False) -> int:
    """ZIP 展開前の安全チェックを行い、申告された展開後合計サイズを返す。

    allow_oversize が False のときは、項目数・1 項目あたりのサイズ・
    合計サイズが上限を超える場合に ValueError を送出する。
    True のとき (ユーザーが警告ダイアログで了承済み) は上限チェックを
    スキップするが、申告サイズの合計が展開先ドライブの空き容量を
    超える場合は、どちらでも何も書き込まずに ValueError を送出する。
    """
    total = sum(info.file_size for info in infos)
    if not allow_oversize:
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(
                f"ZIP 内の項目数が上限を超えています ({len(infos)} 件 > {MAX_ZIP_ENTRIES} 件)"
            )
        for info in infos:
            if info.file_size > MAX_ZIP_FILE_SIZE:
                raise ValueError(
                    "ZIP 内の項目の展開後サイズが上限を超えています "
                    f"({info.filename}: {format_size(info.file_size)} > 上限 {format_size(MAX_ZIP_FILE_SIZE)})"
                )
        if total > MAX_ZIP_TOTAL_SIZE:
            raise ValueError(
                "ZIP の展開後合計サイズが上限を超えています "
                f"({format_size(total)} > 上限 {format_size(MAX_ZIP_TOTAL_SIZE)})"
            )
    free = shutil.disk_usage(dest_dir).free
    if total > free:
        raise ValueError(
            "展開後の合計サイズが展開先の空き容量を超えています "
            f"(展開後サイズ: {format_size(total)} / 空き容量: {format_size(free)})"
        )
    return total


def _copy_zip_entry(inp, out, max_bytes: int, is_cancelled: Optional[CancelCallback]) -> int:
    """ZIP の1項目分のデータを out へ書き出し、実際に書いたバイト数を返す。

    実際に読み出せたバイト数が max_bytes (ヘッダーの申告サイズ) を超えたら、
    申告を詐称する不正な ZIP とみなして ValueError を送出する。
    """
    written = 0
    while True:
        _check_cancelled(is_cancelled)
        chunk = inp.read(COPY_CHUNK_SIZE)
        if not chunk:
            break
        written += len(chunk)
        if written > max_bytes:
            raise ValueError(
                "ZIP 内のデータが申告サイズより大きいため、展開を中止しました "
                f"(申告サイズ: {format_size(max_bytes)} / "
                f"実際に読み出したサイズ: {format_size(written)})"
            )
        out.write(chunk)
    return written


def find_zip_extract_conflicts(archive: str, dest_dir: str) -> list:
    """展開先に同名の既存項目がある ZIP 内項目の相対パス ("a/b.txt") を返す。

    フォルダ項目と既存フォルダの重なりは衝突とみなさない (中身を統合する)。
    種類が違う重なり (ファイルとフォルダ) や、途中のフォルダの位置に
    既存ファイルがある場合は衝突に含める。展開はしない。
    UI が展開前に確認ダイアログを出すかどうか決めるために使う。
    """
    _require_exists(archive)
    dest_abs = os.path.abspath(dest_dir)
    conflicts = []
    seen = set()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = _zip_entry_parts(info.filename)
            if not parts:
                continue
            rel = "/".join(parts)
            if rel in seen:
                continue
            target = os.path.join(dest_abs, *parts)
            conflict = False
            # 途中のフォルダの位置にファイル等があると、その下は展開できない
            for i in range(1, len(parts)):
                ancestor = os.path.join(dest_abs, *parts[:i])
                if os.path.lexists(ancestor) and not os.path.isdir(ancestor):
                    conflict = True
                    break
            if not conflict and os.path.lexists(target):
                if not (info.is_dir() and os.path.isdir(target) and not os.path.islink(target)):
                    conflict = True
            if conflict:
                seen.add(rel)
                conflicts.append(rel)
    return conflicts


def extract_zip(
    archive: str,
    dest_dir: str,
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
    allow_oversize: bool = False,
    on_conflict: str = ZIP_CONFLICT_SKIP,
) -> list:
    """ZIP を dest_dir へ展開し、展開したトップレベル項目のパスのリストを返す。

    同名の既存項目がある場合の扱いは on_conflict で選ぶ。既定は
    ZIP_CONFLICT_SKIP で、既存項目を残してその項目を展開しない (安全側)。
    ZIP_CONFLICT_OVERWRITE のときだけ置き換える (UI で確認済みの場合用)。
    ZIP 内のパスが dest_dir の外を指す項目 (Zip Slip) は
    展開しない。展開先の中にシンボリックリンクがある場合も、そのリンクを経由して
    外へ書き込む項目は展開しない (実パスで確認する)。
    項目数・展開後サイズには安全上限があり、超過する ZIP は展開しない。
    allow_oversize=True のときは上限チェックをスキップする (警告ダイアログで
    ユーザーが了承した場合用)。空き容量チェックと、展開中に実際に書き出した
    バイト数の監視は allow_oversize でも常に有効。

    展開はステージング方式で行う: まず dest_dir 内の一時フォルダへ全部を展開し
    (この時点で CRC 検証まで完了する)、全部成功したら各ファイルを os.replace()
    で本来の場所へ移す。展開中の失敗・キャンセルでは展開先は一切変更されず、
    既存ファイルが壊れることはない。移し替えの途中で失敗した場合は、
    移し替え済みのファイルが残ることがある。
    """
    _require_exists(archive)
    if on_conflict not in (ZIP_CONFLICT_SKIP, ZIP_CONFLICT_OVERWRITE):
        raise ValueError(f"不正な on_conflict です: {on_conflict}")
    if not os.path.isdir(dest_dir):
        raise FileNotFoundError(f"展開先のフォルダが見つかりません: {dest_dir}")
    dest_abs = os.path.abspath(dest_dir)
    dest_real = os.path.normcase(os.path.realpath(dest_abs))

    created: list = []
    seen_top: set = set()
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        total = _check_zip_extract_limits(infos, dest_abs, allow_oversize)
        done = 0
        written_total = 0
        staging = tempfile.mkdtemp(prefix=".ngf-extract-", dir=dest_abs)
        try:
            staged: list = []  # (ステージング内パス, 最終パス) ファイル分
            staged_dirs: list = []  # 最終パス (フォルダ項目分)
            for info in infos:
                _check_cancelled(is_cancelled)
                parts = [p for p in info.filename.replace("\\", "/").split("/") if p not in ("", ".")]
                if not parts or any(p == ".." for p in parts):
                    done += info.file_size
                    continue  # 外側への展開や空の名前は受け付けない
                target = os.path.join(dest_abs, *parts)
                if os.path.normcase(target) != os.path.normcase(dest_abs) and not _is_inside(target, dest_abs):
                    done += info.file_size
                    continue
                if not _realpath_inside(target, dest_real):
                    done += info.file_size
                    continue  # リンク経由で展開先の外へ出る項目は展開しない
                top = os.path.join(dest_abs, parts[0])
                if parts[0] not in seen_top:
                    seen_top.add(parts[0])
                    created.append(top)
                if info.is_dir():
                    staged_dirs.append(target)
                else:
                    staged_path = os.path.join(staging, *parts)
                    os.makedirs(os.path.dirname(staged_path), exist_ok=True)
                    with zf.open(info) as inp, open(staged_path, "wb") as out:
                        written_total += _copy_zip_entry(inp, out, info.file_size, is_cancelled)
                    if written_total > total:
                        raise ValueError(
                            "ZIP の展開サイズが申告された合計を超えたため、展開を中止しました "
                            f"(申告合計: {format_size(total)} / "
                            f"実際の展開サイズ: {format_size(written_total)})"
                        )
                    try:
                        mtime = datetime.datetime(*info.date_time).timestamp()
                        os.utime(staged_path, (mtime, mtime))
                    except (OSError, ValueError, OverflowError):
                        pass
                    staged.append((staged_path, target))
                done += info.file_size
                if progress is not None:
                    progress(done, total)
            # 全部の展開と検証が成功したので、本来の場所へ移す
            blocked_dirs = []  # スキップしたフォルダ (同名ファイルがある等)
            for dir_path in staged_dirs:
                if os.path.lexists(dir_path) and not os.path.isdir(dir_path):
                    if on_conflict == ZIP_CONFLICT_SKIP:
                        blocked_dirs.append(dir_path)
                        continue
                    _remove_any(dir_path)  # 全項目の展開が済んでいるので安全
                os.makedirs(dir_path, exist_ok=True)
            for staged_path, target in staged:
                if any(_is_inside(target, blocked) for blocked in blocked_dirs):
                    continue
                if on_conflict == ZIP_CONFLICT_SKIP and os.path.lexists(target):
                    continue  # 既存項目を残す (無確認上書きをしない)
                parent_dir = os.path.dirname(target)
                try:
                    os.makedirs(parent_dir, exist_ok=True)
                except OSError:
                    if on_conflict == ZIP_CONFLICT_SKIP:
                        continue  # 途中に同名ファイルがある等。既存を壊さず飛ばす
                    raise
                # 移し替え直前に親フォルダの実パスを再確認する (リンク対策)
                if not _realpath_inside(parent_dir, dest_real):
                    continue
                # 退避→差し替え方式なので、種類が違う既存項目 (フォルダ等) も
                # 失敗時に元へ戻せる
                _swap_into_place(staged_path, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    if progress is not None and total == 0:
        progress(0, 0)
    return created


# ----------------------------------------------------------------------
# ZIP の中身の参照 (アーカイブ表示用)
# ----------------------------------------------------------------------
@dataclass
class ArchiveEntry:
    """ZIP 内の1項目 (list_zip_entries が返す、1階層分の表示用情報)。"""

    name: str  # この階層での表示名
    inner_path: str  # ZIP 内のパス ("/" 区切り。フォルダでも末尾に "/" は付けない)
    is_dir: bool
    size: int  # ファイルサイズ (フォルダは 0)
    modified: Optional[datetime.datetime] = None  # 更新日時 (暗黙のフォルダは None)


def _zip_entry_parts(filename: str) -> list:
    """ZIP 内の名前をパーツに分解する。外側を指す要素を含む場合は空リスト (不正)。"""
    parts = [p for p in filename.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return []
    return parts


def list_zip_entries(archive: str, inner_dir: str = "") -> list:
    """ZIP の inner_dir 直下の項目を ArchiveEntry のリストで返す。

    フォルダは、ZIP 内に明示的なフォルダ項目が無くてもファイルのパスから
    補って返す (暗黙のフォルダ)。並びはフォルダを先頭に、名前順。
    inner_dir が存在しない場合は空リストを返す。
    """
    _require_exists(archive)
    prefix = [p for p in inner_dir.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in prefix):
        raise ValueError(f"不正な ZIP 内パスです: {inner_dir}")

    found: dict = {}  # 表示名 -> ArchiveEntry
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            parts = _zip_entry_parts(info.filename)
            if not parts or parts[: len(prefix)] != prefix:
                continue
            rest = parts[len(prefix):]
            if not rest:
                continue  # inner_dir 自身のフォルダ項目
            name = rest[0]
            if len(rest) > 1 or info.is_dir():
                # フォルダ (明示的なフォルダ項目、またはファイルパスから補う暗黙のフォルダ)
                if name not in found:
                    modified = None
                    if len(rest) == 1 and info.is_dir():
                        try:
                            modified = datetime.datetime(*info.date_time)
                        except ValueError:
                            modified = None
                    found[name] = ArchiveEntry(
                        name=name,
                        inner_path="/".join(prefix + [name]),
                        is_dir=True,
                        size=0,
                        modified=modified,
                    )
            else:
                try:
                    modified = datetime.datetime(*info.date_time)
                except ValueError:
                    modified = None
                found[name] = ArchiveEntry(
                    name=name,
                    inner_path="/".join(parts),
                    is_dir=False,
                    size=info.file_size,
                    modified=modified,
                )
    return sorted(found.values(), key=lambda e: (not e.is_dir, e.name.casefold()))


def extract_zip_entry(
    archive: str,
    inner_path: str,
    dest_dir: Optional[str] = None,
    allow_oversize: bool = False,
) -> str:
    """ZIP 内のファイル1つを dest_dir へ展開し、そのパスを返す。

    dest_dir を省略すると一時フォルダを新しく作る (アーカイブ表示から開く用)。
    ZIP 内パスが dest_dir の外を指す場合は展開しない (Zip Slip 対策)。
    展開先の中のシンボリックリンクを経由して外へ書き込む場合も展開しない。
    項目の申告サイズが上限 (MAX_ZIP_FILE_SIZE) を超える場合も展開しない
    (allow_oversize=True のときは上限チェックをスキップする。空き容量
    チェックと申告サイズの監視は常に有効)。

    展開先と同じフォルダの一時ファイルへ展開し、最後まで読み切れた
    (CRC 検証が成功した) 場合だけ os.replace() で本来のファイルに
    置き換える。失敗時は一時ファイルを消し、既存ファイルは変更しない。
    """
    _require_exists(archive)
    parts = _zip_entry_parts(inner_path)
    if not parts:
        raise ValueError(f"不正な ZIP 内パスです: {inner_path}")
    if dest_dir is None:
        dest_dir = tempfile.mkdtemp(prefix="nextgenfiler-zip-")
    dest_abs = os.path.abspath(dest_dir)
    dest_real = os.path.normcase(os.path.realpath(dest_abs))
    target = os.path.join(dest_abs, *parts)
    if not _is_inside(target, dest_abs):
        raise ValueError(f"展開先がフォルダの外になります: {inner_path}")
    if not _realpath_inside(target, dest_real):
        raise ValueError(f"展開先がフォルダの外になります: {inner_path}")

    with zipfile.ZipFile(archive) as zf:
        wanted = "/".join(parts)
        info = None
        for candidate in zf.infolist():
            if not candidate.is_dir() and "/".join(_zip_entry_parts(candidate.filename)) == wanted:
                info = candidate
                break
        if info is None:
            raise FileNotFoundError(f"ZIP 内に見つかりません: {inner_path}")
        if not allow_oversize and info.file_size > MAX_ZIP_FILE_SIZE:
            raise ValueError(
                "項目の展開後サイズが上限を超えています "
                f"({format_size(info.file_size)} > 上限 {format_size(MAX_ZIP_FILE_SIZE)})"
            )
        free = shutil.disk_usage(dest_abs).free
        if info.file_size > free:
            raise ValueError(
                "展開後のサイズが展開先の空き容量を超えています "
                f"(展開後サイズ: {format_size(info.file_size)} / 空き容量: {format_size(free)})"
            )
        parent_dir = os.path.dirname(target)
        os.makedirs(parent_dir, exist_ok=True)
        # 書き込み直前に親フォルダの実パスを再確認する (リンク対策)
        if not _realpath_inside(parent_dir, dest_real):
            raise ValueError(f"展開先がフォルダの外になります: {inner_path}")
        fd, tmp_path = tempfile.mkstemp(prefix=".ngf-", suffix=".tmp", dir=parent_dir)
        try:
            with zf.open(info) as inp, os.fdopen(fd, "wb") as out:
                _copy_zip_entry(inp, out, info.file_size, None)
            try:
                mtime = datetime.datetime(*info.date_time).timestamp()
                os.utime(tmp_path, (mtime, mtime))
            except (OSError, ValueError, OverflowError):
                pass
            # 置き換え直前に親フォルダの実パスを再確認する (リンク対策)
            if not _realpath_inside(parent_dir, dest_real):
                raise ValueError(f"展開先がフォルダの外になります: {inner_path}")
            os.replace(tmp_path, target)
        except BaseException:
            _remove_quietly(tmp_path)  # 失敗した一時ファイルを残さない
            raise
    return target


# ----------------------------------------------------------------------
# ハッシュ計算
# ----------------------------------------------------------------------
HASH_ALGORITHMS = ("sha256", "md5", "sha1", "sha512")  # 既定は SHA-256


def compute_file_hash(
    path: str,
    algorithm: str = "sha256",
    progress: Optional[ProgressCallback] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> str:
    """ファイルのハッシュ値を16進文字列で返す。

    チャンク読みするので、大きなファイルでもメモリを食わず UI も固まらない
    (呼び出し側は別スレッドで実行すること)。キャンセル時は OperationCancelled。
    """
    _require_exists(path)
    try:
        hasher = hashlib.new(algorithm)
    except (ValueError, TypeError):
        raise ValueError(f"未対応のハッシュアルゴリズムです: {algorithm}") from None
    total = os.path.getsize(path)
    done = 0
    with open(path, "rb") as stream:
        while True:
            _check_cancelled(is_cancelled)
            chunk = stream.read(COPY_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total)
    if progress is not None and total == 0:
        progress(0, 0)
    return hasher.hexdigest()


def normalize_hash_text(text: str) -> str:
    """照合用にハッシュ文字列を正規化する (空白・改行を取り除き、小文字にする)。"""
    return "".join((text or "").split()).lower()


def hash_matches(computed: str, expected: str) -> bool:
    """計算したハッシュと期待値が一致するか。期待値が空なら False。

    大文字小文字を区別せず、空白・改行は無視する (公式サイトのコピペ対策)。
    """
    expected_norm = normalize_hash_text(expected)
    return bool(expected_norm) and expected_norm == normalize_hash_text(computed)

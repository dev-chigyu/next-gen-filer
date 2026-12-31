from __future__ import annotations

import datetime
import hashlib
import logging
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

logger = logging.getLogger("NextGenFiler.file_ops")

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
    # リンク経由で内側へ入る場合も検出できるよう実パスで比べる
    parent_abs = os.path.normcase(os.path.realpath(parent))
    path_abs = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([parent_abs, path_abs]) == parent_abs
    except ValueError:  # ドライブが異なる
        return False


def _same_dir(a: str, b: str) -> bool:
    # ジャンクション / シンボリックリンク経由でも同じ実フォルダなら同一とみなす
    # (abspath だけだと、リンク経由で自分自身へ移動して上書き・削除しうる)
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def is_junction(path: str) -> bool:
    """Windows のジャンクション (ディレクトリジャンクション) かどうか。

    Python 3.12+ の os.path.isjunction を使い、無い環境では再解析ポイント
    属性で判定する。ジャンクションは os.path.islink() が False になるため、
    islink だけではリンク先の実体を通常フォルダと誤認してしまう。
    """
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except OSError:
            return False
    if os.name != "nt":
        return False
    try:
        attrs = os.lstat(path).st_file_attributes  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return False
    # FILE_ATTRIBUTE_REPARSE_POINT。シンボリックリンクも再解析ポイントなので除く
    return bool(attrs & 0x400) and not os.path.islink(path)


def is_link_like(path: str) -> bool:
    """シンボリックリンクまたはジャンクション (実体をたどってはいけない項目) か。"""
    return os.path.islink(path) or is_junction(path)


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
_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{i}" for i in range(0, 10)}
    | {f"LPT{i}" for i in range(0, 10)}
)
# Windows は COM¹ のような上付き数字も COM1 として扱う
_SUPERSCRIPT_DIGITS = str.maketrans("¹²³", "123")


def is_reserved_windows_name(name: str) -> bool:
    """Windows の予約名か。"CON .txt" のように拡張子の前に空白や
    ドットがあっても Windows では予約デバイスとして扱われるため、
    拡張子前の末尾空白・ドットを取り除いて判定する。"""
    stem = name.split(".")[0].rstrip(" .").upper().translate(_SUPERSCRIPT_DIGITS)
    return stem in _RESERVED_NAMES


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
    if is_reserved_windows_name(cleaned):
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

    sources = set()
    for old, _new in targets:
        key = os.path.normcase(os.path.abspath(old))
        if key in sources:
            raise BatchRenameError(f"リネーム対象が重複しています: {old}")
        sources.add(key)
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
    except BaseException as exc:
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
        if os.path.lexists(old):
            # 退避中に他プロセスが同じ名前を作っていたら上書きしない
            failures.append((cur, old, "元の名前の項目が既にあります"))
            continue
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


def _make_writable(path: str):
    """既存の権限を保ったまま、書き込みビットだけを足す。

    os.chmod(path, S_IWRITE | S_IREAD) のようにモードを丸ごと置き換えると、
    Linux ではディレクトリの実行権限まで外れてしまい、中身を消せなくなる。
    ディレクトリの場合は中身を消すのに必要な実行ビットも足す (外しはしない)。
    リンク自体は chmod しない (リンク先の権限を書き換えてしまうため)。
    変更した場合は元のモードを返し、呼び出し側が戻せるようにする。
    """
    if is_link_like(path):
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    mode = stat.S_IMODE(st.st_mode)
    new_mode = mode | stat.S_IWUSR
    if stat.S_ISDIR(st.st_mode):
        new_mode |= stat.S_IXUSR
    if new_mode != mode:
        try:
            os.chmod(path, new_mode)
            return mode
        except OSError:
            return None
    return None


def _on_rmtree_error(func, path, _exc_info, restore_modes=None) -> None:
    """rmtree のエラーハンドラ: 読み取り専用属性を外して再試行する (主に Windows)。

    Linux では親フォルダが読み取り専用だと中のファイルを消せないため、
    対象だけでなく親フォルダも書き込み可能にする。親フォルダは削除対象の
    外側にあることがあるため、変更した親と元のモードを restore_modes に
    記録し、_rmtree が削除完了後・失敗時に元へ戻す (記録が無い単独呼び出し
    では、戻せない旨をログに残す)。
    """
    _make_writable(path)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        orig_mode = _make_writable(parent)
        if orig_mode is not None:
            if restore_modes is not None:
                # 同じ親を複数回変更しても、最初に記録した元のモードを保つ
                restore_modes.setdefault(parent, orig_mode)
            else:
                logger.warning(
                    "削除のため親フォルダを書き込み可能にしました: %s", parent
                )
    func(path)


def _rmtree(path: str) -> None:
    """読み取り専用ファイルが混ざっていても止まらない shutil.rmtree。

    削除のために書き込み可能にした親フォルダの権限は、削除が成功しても
    失敗しても元のモードへ戻す (削除対象の外側の権限を緩めたままにしない)。
    """
    restore_modes: dict = {}

    def _handler(func, target, exc_info) -> None:
        _on_rmtree_error(func, target, exc_info, restore_modes)

    try:
        try:
            shutil.rmtree(path, onexc=_handler)
        except TypeError:  # Python 3.11 以前は onexc が無い
            shutil.rmtree(path, onerror=_handler)
    finally:
        for parent, orig_mode in reversed(list(restore_modes.items())):
            # 削除対象の中にあった親は一緒に消えているので戻す必要がない
            if not os.path.lexists(parent) or is_link_like(parent):
                continue
            try:
                os.chmod(parent, orig_mode)
            except OSError:
                logger.warning(
                    "親フォルダの権限を元に戻せませんでした: %s", parent
                )


def _remove_file(path: str) -> None:
    """読み取り専用ファイルでも消せる os.remove。"""
    try:
        os.remove(path)
    except PermissionError:
        _make_writable(path)
        parent = os.path.dirname(os.path.abspath(path))
        orig_mode = _make_writable(parent) if parent else None
        try:
            os.remove(path)
        finally:
            if orig_mode is not None:
                try:
                    os.chmod(parent, orig_mode)  # 親の権限は元に戻す
                except OSError:
                    logger.warning(
                        "親フォルダの権限を元に戻せませんでした: %s", parent
                    )


def _remove_quietly(path: str) -> None:
    """一時ファイルを消す。読み取り専用属性が付いていても消せるようにする。"""
    try:
        _remove_file(path)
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
    kernel32.FindClose.restype = wintypes.BOOL
    kernel32.FindClose.argtypes = [wintypes.HANDLE]

    data = _FindStreamData()
    handle = kernel32.FindFirstStreamW(path, 0, ctypes.byref(data), 0)
    if handle == wintypes.HANDLE(-1).value or handle is None:
        error = ctypes.get_last_error()
        # 38 = ERROR_HANDLE_EOF (ストリーム無し)、1 / 50 = 未対応ファイルシステム
        if error in (1, 38, 50):
            return []
        raise OSError(
            None, f"付随データを確認できませんでした: {path}", None, error
        )
    names = []
    try:
        while True:
            name = data.cStreamName
            if name and name != "::$DATA":
                names.append(name)
            if not kernel32.FindNextStreamW(handle, ctypes.byref(data)):
                error = ctypes.get_last_error()
                # 38 = ERROR_HANDLE_EOF (列挙完了)。それ以外は列挙途中の
                # エラーなので、不完全な一覧を黙って返さず例外にする
                # (残りの付随データがサイレントに消えるのを防ぐ)
                if error not in (0, 38):
                    raise OSError(
                        None,
                        f"付随データを確認できませんでした: {path}",
                        None,
                        error,
                    )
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
                out.flush()
                os.fsync(out.fileno())
        except OSError as exc:
            raise OSError(
                "ファイルの付随データをコピーできませんでした"
                f"（移動先が対応していない可能性があります）: {src}"
            ) from exc


def find_items_with_named_streams(paths, is_cancelled=None) -> list:
    """paths (フォルダは再帰) の中で付随データを持つ項目のリストを返す。

    フォルダ自体の付随データも走査する。ジャンクション / リンク自体は
    確認対象にせず、その先もたどらない (リンク先の付随データを移動元の
    ものとして扱わない)。Windows 以外では常に空リスト。移動前に UI が
    確認を出すために使う。確認に失敗した項目や読めなかったフォルダは
    「付随データなし」とは扱わず、ログに残したうえで確認対象に含める
    (安全側に倒して確認を出す)。is_cancelled が True を返したら
    OperationCancelled を送出して中断する。
    """
    _check_cancelled(is_cancelled)
    if os.name != "nt":
        return []
    found = []

    def _on_walk_error(exc: OSError) -> None:
        logger.warning("フォルダを走査できませんでした: %s (%s)", exc.filename, exc)
        if exc.filename:
            # 中身を確認できなかったフォルダは確認対象に含める (安全側)
            found.append(exc.filename)

    for path in paths:
        _check_cancelled(is_cancelled)
        if is_link_like(path):
            continue
        candidates = [path]
        if os.path.isdir(path):
            for dirpath, dirs, files in os.walk(path, onerror=_on_walk_error):
                _check_cancelled(is_cancelled)
                # ジャンクション / リンク先へは踏み込まない
                dirs[:] = [
                    d for d in dirs if not is_link_like(os.path.join(dirpath, d))
                ]
                candidates.extend(os.path.join(dirpath, d) for d in dirs)
                candidates.extend(
                    os.path.join(dirpath, name)
                    for name in files
                    if not is_link_like(os.path.join(dirpath, name))
                )
        for candidate in candidates:
            _check_cancelled(is_cancelled)
            try:
                if list_named_streams(candidate):
                    found.append(candidate)
            except OSError as exc:
                logger.warning(
                    "付随データを確認できませんでした: %s (%s)", candidate, exc
                )
                found.append(candidate)
    # 走査エラーと候補の両方で入った項目などの重複を取り除く (順序は保つ)
    return list(dict.fromkeys(found))


def _read_zone_identifier(path: str):
    """ファイルの Zone.Identifier (Mark of the Web) の内容を返す。

    Windows 以外・付いていない場合は None。インターネットから
    ダウンロードした ZIP に付いている印で、展開後のファイルへ
    引き継がないと SmartScreen 等の確認が素通りになってしまう。
    """
    if os.name != "nt":
        return None
    try:
        with open(path + ":Zone.Identifier:$DATA", "rb") as f:
            return f.read()
    except OSError:
        return None


def _apply_zone_identifier(path: str, data) -> bool:
    """Zone.Identifier を path へ引き継ぐ。引き継げたら True。

    付けるものが無い場合 (data が空 / Windows 以外) も True。書き込みに
    失敗した場合はログに残して False を返し、呼び出し側が差し替え前に
    中止できるようにする (印の無いファイルが黙って展開先に残るのを防ぐ)。
    """
    if not data or os.name != "nt":
        return True
    try:
        with open(path + ":Zone.Identifier:$DATA", "wb") as f:
            f.write(data)
    except OSError as exc:
        logger.warning(
            "Zone.Identifier (Mark of the Web) を引き継げませんでした: %s (%s)",
            path, exc,
        )
        return False
    return True


def _staging_path(dest_dir: str) -> str:
    """dest_dir 内でまだ存在しない一時パスを返す (差し替え前の置き場所)。"""
    fd, path = tempfile.mkstemp(dir=dest_dir, prefix=".ngf-stage-")
    os.close(fd)
    os.remove(path)
    return path


def _remove_any(path: str) -> None:
    """ファイル / フォルダ / リンクを消す。無ければ何もしない。

    ジャンクションはリンク先を消さず、ジャンクション自体だけを外す。
    """
    if not os.path.lexists(path):
        return
    if is_junction(path):
        os.rmdir(path)
    elif os.path.isdir(path) and not os.path.islink(path):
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
    except BaseException as exc:
        try:
            os.rename(backup, dest)
        except OSError as restore_exc:
            # 戻せなかった場合は、元の項目が退避先に残っていることを
            # 退避パス付きで知らせる (黙って「消えた」ように見せない)
            logger.error(
                "差し替えに失敗し、元の項目を戻せませんでした: %s -> %s (%s)",
                backup, dest, restore_exc,
            )
            raise OSError(
                "差し替えに失敗し、元の項目を元の場所に戻せませんでした。"
                f"元の項目は次の場所に残っています: {backup}"
            ) from exc
        raise
    try:
        _remove_any(backup)
    except OSError as exc:
        # 差し替え自体は完了しているが、旧項目の残骸が残ったことは知らせる
        logger.warning("旧項目の退避を削除できませんでした: %s (%s)", backup, exc)
        raise OSError(
            "差し替えは完了しましたが、古い項目を削除できませんでした。"
            f"次の場所に残っています: {backup}"
        ) from exc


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
        if os.path.lexists(dest) and not os.path.isdir(dest):
            # 既存の宛先が読み取り専用だと Windows の os.replace が
            # PermissionError になるため、先に書き込み可能にしておく
            # (フォルダ統合で読み取り専用ファイルを置き換える場合)
            _make_writable(dest)
        os.replace(tmp_path, dest)
    except BaseException:
        _remove_quietly(tmp_path)
        raise
    if progress is not None and done == 0:
        progress(done_offset, total)


def _folder_total_size(root: str) -> int:
    total = 0
    for dirpath, dirs, files in os.walk(root):
        # ジャンクション / リンク先の実体は数えない (踏み込まない)
        dirs[:] = [d for d in dirs if not is_link_like(os.path.join(dirpath, d))]
        for name in files:
            fp = os.path.join(dirpath, name)
            if not is_link_like(fp):
                try:
                    total += os.path.getsize(fp)
                except OSError:
                    pass
    return total


def _copy_link(src: str, dest: str) -> None:
    """シンボリックリンク / ジャンクションを、実体をたどらずリンクとして複製する。"""
    if is_junction(src):
        try:
            import _winapi

            _winapi.CreateJunction(os.path.realpath(src), dest)
            return
        except (ImportError, OSError) as exc:
            raise OSError(
                f"ジャンクションを複製できませんでした: {src}"
            ) from exc
    os.symlink(os.readlink(src), dest)
    try:
        st = os.lstat(src)
        os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns), follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass


def _replace_with_link(src: str, dest: str) -> None:
    """リンク src を dest の位置へ複製する。既存の dest がある場合は
    先に退避し、リンク作成に失敗したら退避を戻す。

    一般権限の Windows ではシンボリックリンク作成が失敗しやすいため、
    宛先を先に消してから作成すると既存データが消えたままになる。
    """
    if not os.path.lexists(dest):
        _copy_link(src, dest)
        return
    backup = _staging_path(os.path.dirname(os.path.abspath(dest)))
    os.rename(dest, backup)
    try:
        _copy_link(src, dest)
    except BaseException as exc:
        try:
            _remove_any(dest)  # 作りかけがあれば片付ける
            os.rename(backup, dest)
        except OSError as restore_exc:
            logger.error(
                "リンク作成に失敗し、元の項目を戻せませんでした: %s -> %s (%s)",
                backup, dest, restore_exc,
            )
            raise OSError(
                "リンクの作成に失敗し、元の項目を元の場所に戻せませんでした。"
                f"元の項目は次の場所に残っています: {backup}"
            ) from exc
        raise
    try:
        _remove_any(backup)
    except OSError as exc:
        logger.warning("旧項目の退避を削除できませんでした: %s (%s)", backup, exc)
        raise OSError(
            "リンクの作成は完了しましたが、古い項目を削除できませんでした。"
            f"次の場所に残っています: {backup}"
        ) from exc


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
            # フォルダ自体の付随データ (ADS) もコピーする。確認ダイアログで
            # 「一緒にコピーします」と案内しているため、黙って落とさない
            _copy_named_streams(dirpath, target_dir)
            for d in list(dirs):
                full = os.path.join(dirpath, d)
                if is_link_like(full):  # フォルダへのリンクはリンクとして複製する
                    # ジャンクションは os.walk が実フォルダとして辿りうるため、
                    # 必ずここで dirs から外してリンク先へ踏み込まない
                    dirs.remove(d)
                    link_dest = os.path.join(target_dir, d)
                    if os.path.lexists(link_dest):
                        if not merge:
                            continue
                        if os.path.isdir(link_dest) and not is_link_like(link_dest):
                            continue  # 実フォルダが既にあるならそちらを残す
                        # 宛先を先に消さず、退避してから差し替える
                        _replace_with_link(full, link_dest)
                    else:
                        _copy_link(full, link_dest)
            for name in files:
                _check_cancelled(is_cancelled)
                full = os.path.join(dirpath, name)
                target = os.path.join(target_dir, name)
                if is_link_like(full):
                    if merge and os.path.lexists(target):
                        # 宛先を先に消さず、退避してから差し替える
                        _replace_with_link(full, target)
                    else:
                        _copy_link(full, target)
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
    # 実パスで比べる: dest_dir がリンク経由で src の親を指している場合や、
    # dest 自体が src へのリンクの場合に、自分自身へのマージ・上書きに
    # ならないよう別名にする (abspath 比較ではリンク経由を見逃す)
    if os.path.normcase(os.path.realpath(dest)) == os.path.normcase(
        os.path.realpath(src)
    ):
        return unique_path(dest), False
    if not os.path.lexists(dest):
        return dest, False
    if on_conflict == CONFLICT_SKIP:
        raise ItemSkipped(f"同名の項目が既にあります: {_name_of(src)}")
    if (
        on_conflict == CONFLICT_MERGE
        and os.path.isdir(src)
        and not is_link_like(src)
        and os.path.isdir(dest)
        and not is_link_like(dest)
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
        if os.path.isdir(src) and not is_link_like(src):
            _copy_tree_chunked(src, staged, progress, is_cancelled)
        elif is_link_like(src):
            _copy_link(src, staged)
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
        # リンク自体のデバイスで判定する (リンク先のデバイスで判定すると
        # 同一ドライブ間のリンク移動で誤判定して rename が落ちる)
        same_device = os.lstat(src).st_dev == os.stat(dest_dir).st_dev
    except OSError:
        same_device = False
    if merging:
        # フォルダ統合は既存の dest の中へ直接コピーしてから元を消す。
        # コピーが完全に成功するまで移動元は消さない。途中失敗時は
        # 宛先が一部統合済みであることを明示する (完全ロールバックはしない)
        try:
            _copy_tree_chunked(src, dest, progress, is_cancelled, merge=True)
        except OperationCancelled:
            logger.warning(
                "フォルダ統合移動がキャンセルされました。移動元は残っていますが、"
                "宛先は一部統合済みの可能性があります: %s -> %s", src, dest,
            )
            raise
        except BaseException as exc:
            raise OSError(
                "フォルダ統合移動が途中で失敗しました。移動元は残っていますが、"
                f"宛先は一部統合済みの可能性があります: {src} -> {dest} ({exc})"
            ) from exc
        try:
            _rmtree(src)
        except OSError as exc:
            raise OSError(
                "フォルダ統合のコピーは完了しましたが、移動元を削除できませんでした。"
                f"移動元と宛先の両方にデータが残っています: {src} / {dest} ({exc})"
            ) from exc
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
        if os.path.isdir(src) and not is_link_like(src):
            _copy_tree_chunked(src, staged, progress, is_cancelled)
        elif is_link_like(src):
            _copy_link(src, staged)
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

    if is_junction(path):
        os.rmdir(path)  # リンク先は消さず、ジャンクション自体だけを外す
    elif os.path.isdir(path) and not os.path.islink(path):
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
def _write_zip_entry(zf, full: str, arcname: str, is_cancelled=None) -> None:
    """1ファイルを ZIP へ書き込む。

    ZIP の日時形式は 1980〜2107 年しか表せないため、範囲外の更新日時の
    ファイルは ZipInfo の date_time を範囲内へ丸めて手動で書き込む
    (zf.write 任せだと ValueError で圧縮全体が落ちる)。範囲内は従来通り
    zf.write に任せる。
    """
    try:
        st = os.stat(full)
    except OSError:
        st = None
    try:
        local = (
            datetime.datetime.fromtimestamp(st.st_mtime) if st is not None else None
        )
    except (OSError, OverflowError, ValueError):
        # 日時を判別できない場合も、1980-01-01 として書き込む側へ倒す
        local = None
    if local is not None and 1980 <= local.year <= 2107:
        zf.write(full, arcname)
        return
    if local is None or local.year < 1980:
        date_time = (1980, 1, 1, 0, 0, 0)
    else:
        date_time = (2107, 12, 31, 23, 59, 58)
    zip_name = arcname.replace(os.sep, "/") if os.sep != "/" else arcname
    zinfo = zipfile.ZipInfo(zip_name, date_time=date_time)
    zinfo.compress_type = zipfile.ZIP_DEFLATED
    zinfo.create_system = 0 if os.name == "nt" else 3
    if st is not None:
        zinfo.external_attr = (st.st_mode & 0xFFFF) << 16
    with open(full, "rb") as inp, zf.open(zinfo, mode="w") as out:
        while True:
            _check_cancelled(is_cancelled)
            chunk = inp.read(COPY_CHUNK_SIZE)
            if not chunk:
                break
            out.write(chunk)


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
    else:
        # 作成先フォルダの外を指す名前 (絶対パス・..・区切り文字入り) は受け付けない
        if (
            not archive_name.strip()
            or archive_name.strip() in (".", "..")
            or "/" in archive_name
            or "\\" in archive_name
            or ":" in archive_name
            or "\x00" in archive_name
        ):
            raise ValueError(f"ZIP ファイル名が不正です: {archive_name!r}")
        archive_name = archive_name.strip()
        if not archive_name.lower().endswith(".zip"):
            archive_name += ".zip"
        # 予約名 (CON.zip / "CON .zip" 等)・禁止文字・末尾ドットも受け付けない
        validate_item_name(archive_name)
    dest = unique_path(os.path.join(dest_dir, archive_name))

    entries = []  # (実パス, ZIP 内の名前)
    total = 0
    for p in paths:
        parent = os.path.dirname(os.path.abspath(p))
        if is_link_like(p):
            # 直指定のシンボリックリンク / ジャンクションは ZIP に格納
            # できない。リンク先の実体を黙って格納しないよう明示的に弾く
            # (フォルダ内のリンクは従来通り格納せず飛ばす)
            raise ValueError(
                f"シンボリックリンク / ジャンクションは圧縮できません: {p}"
            )
        if os.path.isdir(p):
            for dirpath, dirs, files in os.walk(p):
                # ジャンクション / リンク先へは踏み込まない
                dirs[:] = [
                    d for d in dirs if not is_link_like(os.path.join(dirpath, d))
                ]
                dirs.sort()
                for name in sorted(files):
                    full = os.path.join(dirpath, name)
                    if is_link_like(full):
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

    # 重複した ZIP 内名前 (大文字小文字違い含む) は、展開時に静かに
    # 上書きされてしまうため、圧縮前に弾く
    seen_arcnames = set()
    for _full, arcname in entries:
        key = arcname.replace("\\", "/").casefold()
        if key in seen_arcnames:
            raise ValueError(
                f"ZIP 内で名前が重複するため圧縮できません: {arcname}"
            )
        seen_arcnames.add(key)

    done = 0
    # 一時ファイルへ書いて完成してから本来の名前へ差し替える。
    # 途中で異常終了しても、宛先に壊れた ZIP が残らない
    fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".ngf-", suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for full, arcname in entries:
                _check_cancelled(is_cancelled)
                _write_zip_entry(zf, full, arcname, is_cancelled)
                try:
                    done += os.path.getsize(full)
                except OSError:
                    pass
                if progress is not None:
                    progress(done, total)
        # 書き込み中に同名ファイルが出来ていたら別名にする (上書きしない)
        dest = unique_path(dest)
        os.replace(tmp_path, dest)
    except BaseException:
        _remove_quietly(tmp_path)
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


def _deduped_zip_infos(infos: list) -> list:
    """ZIP 内項目の重複・衝突を「最後のエントリ優先」で1つに統一する。

    一覧表示 (list_zip_entries)・全体展開 (extract_zip)・単一項目展開
    (extract_zip_entry)・評価・衝突検出で扱いを一致させるための共通処理。
    キーは大文字小文字を区別しない相対パスで、次をすべて後勝ちにする:
    - 同名 / 大文字小文字だけ違う項目同士
    - ファイル a とフォルダ a/ の衝突 (後勝ちで一方のみ残す)
    - ファイル a とその下の a/b (後から来た側に合わせて他方を外す)
    置き換えられた項目はログに残し、黙って消えたように見せない。
    不正な名前の項目はそのまま末尾に残す (各呼び出し側で弾く)。
    """
    entries: dict = {}   # casefold した相対パス -> ZipInfo (挿入順 = 採用順)
    children: dict = {}  # 親キー -> その下にある項目キーの集合
    invalid: list = []

    def _remove(key: str, replaced_by) -> None:
        old = entries.pop(key, None)
        if old is None:
            return
        logger.warning(
            "ZIP 内の重複・衝突する項目は最後のものを採用します: "
            "%s は %s に置き換えられました",
            old.filename, replaced_by.filename,
        )
        parts = key.split("/")
        for i in range(1, len(parts)):
            siblings = children.get("/".join(parts[:i]))
            if siblings is not None:
                siblings.discard(key)
                if not siblings:
                    del children["/".join(parts[:i])]

    for info in infos:
        parts = _zip_entry_parts(info.filename)
        if not parts:
            invalid.append(info)
            continue
        key = "/".join(parts).casefold()
        ancestors = ["/".join(parts[:i]).casefold() for i in range(1, len(parts))]
        # 途中にファイルがある形 (a の下の a/b 等) は、後から来た項目を
        # 優先して途中のファイルを外す
        for ancestor in ancestors:
            existing = entries.get(ancestor)
            if existing is not None and not existing.is_dir():
                _remove(ancestor, info)
        # 同じ場所の項目 (大文字小文字違い・ファイル/フォルダ違い含む)
        if key in entries:
            _remove(key, info)
        # ファイルが勝つ場合は、その下の項目は共存できないので外す
        if not info.is_dir() and key in children:
            for descendant in list(children[key]):
                _remove(descendant, info)
            children.pop(key, None)
        entries[key] = info
        for ancestor in ancestors:
            children.setdefault(ancestor, set()).add(key)
    return list(entries.values()) + invalid


def evaluate_zip_archive(
    archive: str,
    dest_dir: Optional[str] = None,
    is_cancelled: Optional[CancelCallback] = None,
) -> ZipAssessment:
    """ZIP の中央ディレクトリだけを読んで、展開前の警告要否を評価する。

    展開はしない。dest_dir を渡すと空き容量不足も警告理由に含める。
    通常の ZIP では reasons が空になり、警告なしで展開できる。
    is_cancelled が True を返したら OperationCancelled で中断する。
    """
    _check_cancelled(is_cancelled)
    _require_exists(archive)
    archive_size = os.path.getsize(archive)
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
    total = 0
    for index, info in enumerate(infos):
        if index % 1024 == 0:
            _check_cancelled(is_cancelled)
        total += info.file_size
    _check_cancelled(is_cancelled)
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
    wanted = "/".join(parts).casefold()
    with zipfile.ZipFile(archive) as zf:
        # 大文字小文字を区別しないキーで最後のエントリを採用する
        # (一覧表示・展開と統一。表示と実際に開くファイルが食い違う
        # spoofing を防ぐ)。最後がフォルダならファイルとしては無い扱い
        info = None
        for candidate in _deduped_zip_infos(zf.infolist()):
            candidate_parts = _zip_entry_parts(candidate.filename)
            if (
                not candidate.is_dir()
                and "/".join(candidate_parts).casefold() == wanted
            ):
                info = candidate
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
        display_name=_zip_entry_parts(info.filename)[-1],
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


def find_zip_extract_conflicts(
    archive: str,
    dest_dir: str,
    is_cancelled: Optional[CancelCallback] = None,
) -> list:
    """展開先に同名の既存項目がある ZIP 内項目の相対パス ("a/b.txt") を返す。

    フォルダ項目と既存フォルダの重なりは衝突とみなさない (中身を統合する)。
    種類が違う重なり (ファイルとフォルダ) や、途中のフォルダの位置に
    既存ファイルがある場合は衝突に含める。展開はしない。
    UI が展開前に確認ダイアログを出すかどうか決めるために使う。
    ZIP 内の重複・大文字小文字違いは展開と同じく最後のエントリで判定する
    (ZIP 内同士の重なり自体は衝突として報告しない)。既存項目との衝突
    判定は従来通り展開先の実在確認による。
    is_cancelled が True を返したら OperationCancelled で中断する。
    """
    _check_cancelled(is_cancelled)
    _require_exists(archive)
    dest_abs = os.path.abspath(dest_dir)
    conflicts = []
    with zipfile.ZipFile(archive) as zf:
        infos = _deduped_zip_infos(zf.infolist())
    for info in infos:
        _check_cancelled(is_cancelled)
        parts = _zip_entry_parts(info.filename)
        if not parts:
            continue
        rel = "/".join(parts)
        target = os.path.join(dest_abs, *parts)
        conflict = False
        # 途中のフォルダの位置にファイル等があると、その下は展開できない
        for i in range(1, len(parts)):
            ancestor = os.path.join(dest_abs, *parts[:i])
            if os.path.lexists(ancestor) and (
                not os.path.isdir(ancestor) or is_link_like(ancestor)
            ):
                conflict = True
                break
        if not conflict and os.path.lexists(target):
            if not (
                info.is_dir()
                and os.path.isdir(target)
                and not is_link_like(target)
            ):
                conflict = True
        if conflict:
            conflicts.append(rel)
    return conflicts


def _ensure_extract_parent(parent_dir: str, dest_abs: str, on_conflict: str) -> bool:
    """展開先の親フォルダを用意する。用意できなければ False。

    明示的なフォルダ項目が無い ZIP (d/file.txt だけ) で、展開先に
    同名ファイル d がある場合でも、上書き確認済みなら退避方式で
    フォルダに差し替える。途中のリンクも同じ扱いにし、リンク先へ
    書き込まない。スキップ指定のときは既存項目を壊さず False。
    """
    rel = os.path.relpath(parent_dir, dest_abs)
    if rel == ".":
        return True
    current = dest_abs
    for part in rel.split(os.sep):
        current = os.path.join(current, part)
        if os.path.lexists(current) and (
            not os.path.isdir(current) or is_link_like(current)
        ):
            if on_conflict == ZIP_CONFLICT_SKIP:
                return False
            empty_dir = tempfile.mkdtemp(prefix=".ngf-stage-dir-", dir=dest_abs)
            try:
                _swap_into_place(empty_dir, current)
            except BaseException:
                try:
                    _remove_any(empty_dir)
                except OSError:
                    pass
                raise
    os.makedirs(parent_dir, exist_ok=True)
    return True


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

    zone_identifier = _read_zone_identifier(archive)
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        total = _check_zip_extract_limits(infos, dest_abs, allow_oversize)
        # 重複・大文字小文字違い・ファイル/フォルダ衝突は、大文字小文字を
        # 区別しないキーで最後のエントリを採用する (一覧表示・単一項目
        # 展開と統一)。展開先の既存項目との衝突判定は従来通り後段で行う
        infos = _deduped_zip_infos(infos)
        done = 0
        written_total = 0
        staging = tempfile.mkdtemp(prefix=".ngf-extract-", dir=dest_abs)
        try:
            staged: list = []  # (ステージング内パス, 最終パス) ファイル分
            staged_dirs: list = []  # 最終パス (フォルダ項目分)
            for info in infos:
                _check_cancelled(is_cancelled)
                parts = _zip_entry_parts(info.filename)
                if not parts:
                    done += info.file_size
                    continue  # 外側への展開・危険な名前・空の名前は受け付けない
                target = os.path.join(dest_abs, *parts)
                if os.path.normcase(target) != os.path.normcase(dest_abs) and not _is_inside(target, dest_abs):
                    done += info.file_size
                    continue
                if not _realpath_inside(target, dest_real):
                    done += info.file_size
                    continue  # リンク経由で展開先の外へ出る項目は展開しない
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
            extracted_tops: list = []  # 実際に展開したトップレベル項目
            seen_tops: set = set()

            def _note_extracted(target_path: str) -> None:
                rel = os.path.relpath(target_path, dest_abs)
                top_name = rel.split(os.sep)[0]
                if top_name not in seen_tops:
                    seen_tops.add(top_name)
                    extracted_tops.append(os.path.join(dest_abs, top_name))

            for dir_path in staged_dirs:
                # 作成直前に実パスを再確認する (途中にリンクが挟まっていたら
                # 展開先の外へフォルダを作らない)
                parent_dir = os.path.dirname(dir_path)
                if not _realpath_inside(parent_dir, dest_real):
                    blocked_dirs.append(dir_path)
                    continue
                if not _ensure_extract_parent(parent_dir, dest_abs, on_conflict):
                    blocked_dirs.append(dir_path)
                    continue
                if os.path.lexists(dir_path) and (
                    not os.path.isdir(dir_path) or is_link_like(dir_path)
                ):
                    if on_conflict == ZIP_CONFLICT_SKIP:
                        blocked_dirs.append(dir_path)
                        continue
                    # 既存項目を即削除せず、空フォルダと退避方式で差し替える
                    # (失敗したら既存項目が戻る)
                    empty_dir = tempfile.mkdtemp(
                        prefix=".ngf-stage-dir-", dir=dest_abs
                    )
                    try:
                        _swap_into_place(empty_dir, dir_path)
                    except BaseException:
                        try:
                            _remove_any(empty_dir)
                        except OSError:
                            pass
                        raise
                else:
                    os.makedirs(dir_path, exist_ok=True)
                _note_extracted(dir_path)
            for staged_path, target in staged:
                if any(_is_inside(target, blocked) for blocked in blocked_dirs):
                    continue
                if on_conflict == ZIP_CONFLICT_SKIP and os.path.lexists(target):
                    continue  # 既存項目を残す (無確認上書きをしない)
                parent_dir = os.path.dirname(target)
                # 親フォルダを作る前に実パスを確認する (リンク経由で
                # 展開先の外へフォルダを作らない)
                if not _realpath_inside(parent_dir, dest_real):
                    continue
                try:
                    if not _ensure_extract_parent(parent_dir, dest_abs, on_conflict):
                        continue  # 途中に同名ファイルがある等。既存を壊さず飛ばす
                except OSError:
                    if on_conflict == ZIP_CONFLICT_SKIP:
                        continue
                    raise
                # 移し替え直前に親フォルダの実パスを再確認する (リンク対策)
                if not _realpath_inside(parent_dir, dest_real):
                    continue
                # 元 ZIP の Mark of the Web は、差し替え前のステージング内
                # ファイルへ引き継ぐ。引き継げない場合はその項目を展開せず
                # 例外で知らせる (印の無いファイルが黙って残るのを防ぐ。
                # 既存項目も差し替え前なのでそのまま残る)
                if _apply_zone_identifier(staged_path, zone_identifier) is False:
                    raise OSError(
                        "Zone.Identifier (Mark of the Web) を引き継げなかった"
                        f"ため、この項目の展開を中止しました: {target}"
                    )
                # 退避→差し替え方式なので、種類が違う既存項目 (フォルダ等) も
                # 失敗時に元へ戻せる
                _swap_into_place(staged_path, target)
                _note_extracted(target)
        finally:
            try:
                _rmtree(staging)
            except OSError as exc:
                # 残骸が残ったことを黙って放置せずログに残す
                logger.warning(
                    "ZIP 展開の一時フォルダを削除できませんでした: %s (%s)",
                    staging, exc,
                )
    if progress is not None:
        progress(total, total)
    # 実際に展開したトップレベル項目だけを返す (全件スキップなら空リスト)
    return extracted_tops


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
    """ZIP 内の名前をパーツに分解する。不正な名前を含む場合は空リスト。

    外側を指す要素 ("..") に加え、Windows で危険・作成不能な名前も弾く:
    ":" を含む名前 (NTFS の付随データ狙い。ドライブ文字 "C:" も含む)、
    予約名 (CON / NUL / COM1 等)、末尾のドット・空白、その他の使用禁止文字。
    これらは展開だけでなく一覧表示・単一項目展開でも不正として扱う
    (Zip Slip 対策と同じ「受け付けない」方針)。
    """
    parts = [p for p in filename.replace("\\", "/").split("/") if p not in ("", ".")]
    for part in parts:
        if part == "..":
            return []
        if part != part.rstrip(" ."):
            return []  # 末尾ドット / 空白は Windows で別名に化ける
        if any(c in _INVALID_NAME_CHARS or ord(c) < 32 for c in part):
            return []  # ":" (付随データ・ドライブ文字) や * ? " < > | 等
        if is_reserved_windows_name(part):
            return []
    return parts


def list_zip_entries(archive: str, inner_dir: str = "") -> list:
    """ZIP の inner_dir 直下の項目を ArchiveEntry のリストで返す。

    フォルダは、ZIP 内に明示的なフォルダ項目が無くてもファイルのパスから
    補って返す (暗黙のフォルダ)。並びはフォルダを先頭に、名前順。
    inner_dir が存在しない場合は空リストを返す。
    重複・大文字小文字違い・ファイル a とフォルダ a/ の衝突は、展開と
    同じく大文字小文字を区別しないキーで最後のエントリを採用する
    (表示と実際に展開されるものが食い違わないようにする)。
    """
    _require_exists(archive)
    prefix = [p for p in inner_dir.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in prefix):
        raise ValueError(f"不正な ZIP 内パスです: {inner_dir}")
    prefix_key = [p.casefold() for p in prefix]

    found: dict = {}  # 大文字小文字を区別しない表示名 -> ArchiveEntry
    with zipfile.ZipFile(archive) as zf:
        infos = _deduped_zip_infos(zf.infolist())
    for info in infos:
        parts = _zip_entry_parts(info.filename)
        if not parts or [p.casefold() for p in parts[: len(prefix)]] != prefix_key:
            continue
        rest = parts[len(prefix):]
        if not rest:
            continue  # inner_dir 自身のフォルダ項目
        name = rest[0]
        key = name.casefold()
        if len(rest) > 1 or info.is_dir():
            # フォルダ (明示的なフォルダ項目、またはファイルパスから補う暗黙のフォルダ)
            modified = None
            if len(rest) == 1 and info.is_dir():
                try:
                    modified = datetime.datetime(*info.date_time)
                except ValueError:
                    modified = None
            existing = found.get(key)
            if existing is not None and existing.is_dir and modified is None:
                # 暗黙のフォルダで上書きする場合も、明示項目の更新日時は残す。
                # 表示名・パスは最後のエントリの表記に合わせる
                modified = existing.modified
            found[key] = ArchiveEntry(
                name=name,
                inner_path="/".join(parts[: len(prefix)] + [name]),
                is_dir=True,
                size=0,
                modified=modified,
            )
        else:
            try:
                modified = datetime.datetime(*info.date_time)
            except ValueError:
                modified = None
            found[key] = ArchiveEntry(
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

    with zipfile.ZipFile(archive) as zf:
        # 大文字小文字を区別しないキーで最後のエントリを採用する
        # (一覧表示・全体展開と統一)。最後がフォルダなら無い扱い。
        # 展開先の名前は採用エントリの実表記に合わせる
        wanted = "/".join(parts).casefold()
        info = None
        for candidate in _deduped_zip_infos(zf.infolist()):
            candidate_parts = _zip_entry_parts(candidate.filename)
            if (
                not candidate.is_dir()
                and "/".join(candidate_parts).casefold() == wanted
            ):
                info = candidate
        if info is None:
            raise FileNotFoundError(f"ZIP 内に見つかりません: {inner_path}")
        parts = _zip_entry_parts(info.filename)
        target = os.path.join(dest_abs, *parts)
        if not _is_inside(target, dest_abs):
            raise ValueError(f"展開先がフォルダの外になります: {inner_path}")
        if not _realpath_inside(target, dest_real):
            raise ValueError(f"展開先がフォルダの外になります: {inner_path}")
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
            # 元 ZIP の Mark of the Web は置き換え前の一時ファイルへ
            # 引き継ぐ。引き継げない場合は置き換えず例外で知らせる
            # (印の無いファイルが黙って残らず、既存ファイルも壊れない)
            if _apply_zone_identifier(
                tmp_path, _read_zone_identifier(archive)
            ) is False:
                raise OSError(
                    "Zone.Identifier (Mark of the Web) を引き継げなかった"
                    f"ため、展開を中止しました: {target}"
                )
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

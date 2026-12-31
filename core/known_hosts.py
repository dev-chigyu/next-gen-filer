from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import tempfile
import threading

logger = logging.getLogger("NextGenFiler")

STATUS_KNOWN = "known"  # 保存済みの鍵と一致した
STATUS_UNKNOWN = "unknown"  # このホストの鍵はまだ保存されていない（初めての接続）
STATUS_CHANGED = "changed"  # 保存済みの鍵と違う（サーバーの入れ替え、または中間者攻撃の可能性）


def host_label(host: str, port: int) -> str:
    host = host.strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]  # IPv6 の "[::1]" 入力で "[[::1]]:22" にならないように
    return host if port == 22 else f"[{host}]:{port}"


def fingerprint(key_blob: bytes) -> str:
    """OpenSSH と同じ形式のフィンガープリント（SHA256:xxxx...）"""
    digest = hashlib.sha256(key_blob).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


class KnownHosts:
    # 同じプロセス内での同時更新 (読み込み→保存の競合) で記録が
    # 消えないよう、更新はロックで直列化する。保存自体は一時ファイル
    # 経由のアトミック置換なので、途中終了でもファイルは壊れない
    _lock = threading.RLock()

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> list:
        """[(ホスト表記, 鍵の種類, 鍵のバイト列), ...]。壊れた行はログに残して無視する。

        ファイル自体が UTF-8 として読めないほど破損している場合は、
        例外で接続処理を落とさず、ログに残して破損ファイルを退避した
        うえで空扱いにする (退避先に元の内容が残るので復旧できる)。
        """
        # 退避と保存が競合しないようロックで直列化する (更新系は既に
        # ロック保持中に呼ぶため RLock にしている)
        with self._lock:
            return self._load_locked()

    def _load_locked(self) -> list:
        try:
            with open(self.path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return []
        except UnicodeDecodeError as exc:
            logger.warning(
                "known_hosts が破損しているため退避して空扱いにします: %s (%s)",
                self.path, exc,
            )
            self._backup_corrupt_file()
            return []

        entries = []
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 3:
                logger.warning("known_hosts の壊れた行を無視しました: %s", line)
                continue
            try:
                blob = base64.b64decode(parts[2], validate=True)
            except (ValueError, binascii.Error):
                logger.warning("known_hosts の壊れた行を無視しました: %s", line)
                continue
            entries.append((parts[0], parts[1], blob))
        return entries

    def _backup_corrupt_file(self) -> None:
        """破損した known_hosts を上書きせず退避する。失敗しても例外にしない。"""
        backup = self.path + ".corrupt"
        n = 2
        while os.path.lexists(backup):
            backup = f"{self.path}.corrupt-{n}"
            n += 1
        try:
            os.replace(self.path, backup)
            logger.warning("破損した known_hosts を退避しました: %s", backup)
        except OSError as exc:
            logger.warning(
                "破損した known_hosts を退避できませんでした: %s (%s)",
                self.path, exc,
            )

    def _save(self, entries: list) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".kh-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                for label, key_type, blob in entries:
                    f.write(f"{label} {key_type} {base64.b64encode(blob).decode('ascii')}\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise

    # ---- 参照 --------------------------------------------------------
    def lookup(self, host: str, port: int) -> list:
        """このホストの保存済みの鍵 [(鍵の種類, 鍵のバイト列), ...]"""
        label = host_label(host, port)
        return [(t, b) for h, t, b in self._load() if h == label]

    def known_types(self, host: str, port: int) -> list:
        return [t for t, _ in self.lookup(host, port)]

    def status(self, host: str, port: int, key_type: str, key_blob: bytes) -> str:
        stored = self.lookup(host, port)
        if not stored:
            return STATUS_UNKNOWN
        if any(t == key_type and b == key_blob for t, b in stored):
            return STATUS_KNOWN
        return STATUS_CHANGED

    # ---- 更新 --------------------------------------------------------
    @staticmethod
    def _validate(host: str, port: int, key_type: str) -> str:
        """保存前に検証し、ホスト表記を返す。

        host に空白・改行が混ざると known_hosts へ行を注入して
        記録を壊せるため、ここで必ず弾く。
        """
        if not host or not host.strip():
            raise ValueError("ホスト名が空です")
        if any(c.isspace() or ord(c) < 32 for c in host.strip()):
            raise ValueError("ホスト名に空白や制御文字は使えません")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("ポート番号が不正です")
        if not key_type or any(c.isspace() or ord(c) < 32 for c in key_type):
            raise ValueError("鍵の種類が不正です")
        label = host_label(host, port)
        if any(c.isspace() for c in label):
            raise ValueError("ホスト名が不正です")
        return label

    def add(self, host: str, port: int, key_type: str, key_blob: bytes) -> None:
        """鍵を信頼済みとして保存する。同じホスト・同じ種類の古い鍵は置き換える。"""
        label = self._validate(host, port, key_type)
        with self._lock:
            entries = [e for e in self._load() if not (e[0] == label and e[1] == key_type)]
            entries.append((label, key_type, key_blob))
            self._save(entries)

    def replace(self, host: str, port: int, key_type: str, key_blob: bytes) -> None:
        """このホストの鍵を新しいものへ原子的に置き換える。

        古い鍵を先に消してから保存すると、保存に失敗したときに
        既知鍵が消えて次回の警告が弱くなってしまう (MITM ダウングレード)。
        ここでは全種類の古い鍵の削除と新しい鍵の追加を1回の保存で行うため、
        保存に失敗しても元の記録がそのまま残る。
        """
        label = self._validate(host, port, key_type)
        with self._lock:
            entries = [e for e in self._load() if e[0] != label]
            entries.append((label, key_type, key_blob))
            self._save(entries)

    def remove(self, host: str, port: int) -> None:
        label = host_label(host, port)
        with self._lock:
            entries = self._load()
            remaining = [e for e in entries if e[0] != label]
            if len(remaining) != len(entries):
                self._save(remaining)

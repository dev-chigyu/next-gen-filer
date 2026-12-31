import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import file_ops  # noqa: E402


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class FileOpsTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.src = os.path.join(self.root, "src")
        self.dst = os.path.join(self.root, "dst")
        os.makedirs(self.src)
        os.makedirs(self.dst)

    def tearDown(self):
        self._tmp.cleanup()


class UniquePathTests(FileOpsTestCase):
    def test_returns_same_when_free(self):
        p = os.path.join(self.root, "a.txt")
        self.assertEqual(file_ops.unique_path(p), p)

    def test_file_gets_numbered_before_extension(self):
        p = os.path.join(self.root, "a.txt")
        write(p)
        self.assertEqual(file_ops.unique_path(p), os.path.join(self.root, "a (2).txt"))
        write(os.path.join(self.root, "a (2).txt"))
        self.assertEqual(file_ops.unique_path(p), os.path.join(self.root, "a (3).txt"))

    def test_folder_with_dot_keeps_whole_name(self):
        p = os.path.join(self.root, "v1.2")
        os.makedirs(p)
        self.assertEqual(file_ops.unique_path(p), os.path.join(self.root, "v1.2 (2)"))


class CopyTests(FileOpsTestCase):
    def test_copy_file(self):
        write(os.path.join(self.src, "a.txt"), "hello")
        dest = file_ops.copy_item(os.path.join(self.src, "a.txt"), self.dst)
        self.assertEqual(dest, os.path.join(self.dst, "a.txt"))
        self.assertEqual(read(dest), "hello")
        self.assertTrue(os.path.exists(os.path.join(self.src, "a.txt")))

    def test_copy_does_not_overwrite_existing(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.copy_item(os.path.join(self.src, "a.txt"), self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertEqual(dest, os.path.join(self.dst, "a (2).txt"))
        self.assertEqual(read(dest), "new")

    def test_copy_into_same_folder_makes_numbered_copy(self):
        write(os.path.join(self.src, "a.txt"), "hello")
        dest = file_ops.copy_item(os.path.join(self.src, "a.txt"), self.src)
        self.assertEqual(dest, os.path.join(self.src, "a (2).txt"))
        self.assertEqual(read(os.path.join(self.src, "a.txt")), "hello")

    def test_copy_folder_recursively(self):
        write(os.path.join(self.src, "d", "sub", "f.txt"), "deep")
        dest = file_ops.copy_item(os.path.join(self.src, "d"), self.dst)
        self.assertEqual(read(os.path.join(dest, "sub", "f.txt")), "deep")

    def test_copy_folder_into_itself_is_rejected(self):
        folder = os.path.join(self.src, "d")
        os.makedirs(os.path.join(folder, "child"))
        with self.assertRaises(ValueError):
            file_ops.copy_item(folder, folder)
        with self.assertRaises(ValueError):
            file_ops.copy_item(folder, os.path.join(folder, "child"))

    def test_copy_missing_source(self):
        with self.assertRaises(FileNotFoundError):
            file_ops.copy_item(os.path.join(self.src, "nope"), self.dst)


class MoveTests(FileOpsTestCase):
    def test_move_file(self):
        write(os.path.join(self.src, "a.txt"), "hello")
        dest = file_ops.move_item(os.path.join(self.src, "a.txt"), self.dst)
        self.assertEqual(read(dest), "hello")
        self.assertFalse(os.path.exists(os.path.join(self.src, "a.txt")))

    def test_move_does_not_overwrite_existing(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.move_item(os.path.join(self.src, "a.txt"), self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertEqual(read(dest), "new")

    def test_move_to_same_folder_is_skipped(self):
        p = os.path.join(self.src, "a.txt")
        write(p, "hello")
        with self.assertRaises(file_ops.ItemSkipped):
            file_ops.move_item(p, self.src)
        self.assertEqual(read(p), "hello")

    def test_move_to_same_folder_counts_as_skipped_in_batch(self):
        p = os.path.join(self.src, "a.txt")
        write(p, "hello")
        result = file_ops.run_batch([p], lambda path: file_ops.move_item(path, self.src))
        self.assertEqual(result.success_count, 0)
        self.assertEqual(result.skipped, [p])
        self.assertEqual(result.failed, [])

    def test_move_folder_into_itself_is_rejected(self):
        folder = os.path.join(self.src, "d")
        os.makedirs(os.path.join(folder, "child"))
        with self.assertRaises(ValueError):
            file_ops.move_item(folder, os.path.join(folder, "child"))
        self.assertTrue(os.path.isdir(folder))

    def test_move_root_is_rejected(self):
        with self.assertRaises(ValueError):
            file_ops.move_item(os.path.abspath(os.sep), self.dst)


class DeleteTests(FileOpsTestCase):
    def test_permanent_delete_file_and_folder(self):
        f = os.path.join(self.src, "a.txt")
        d = os.path.join(self.src, "d")
        write(f)
        write(os.path.join(d, "x.txt"))
        file_ops.delete_item(f, permanent=True)
        file_ops.delete_item(d, permanent=True)
        self.assertFalse(os.path.exists(f))
        self.assertFalse(os.path.exists(d))

    def test_delete_root_is_rejected(self):
        with self.assertRaises(ValueError):
            file_ops.delete_item(os.path.abspath(os.sep), permanent=True)

    def test_trash_without_send2trash_raises(self):
        f = os.path.join(self.src, "a.txt")
        write(f)
        with mock.patch.object(file_ops, "_send2trash", None):
            with self.assertRaises(RuntimeError):
                file_ops.delete_item(f, permanent=False)
        self.assertTrue(os.path.exists(f))  # 何も消えていない

    def test_trash_uses_send2trash(self):
        f = os.path.join(self.src, "a.txt")
        write(f)
        fake = mock.Mock()
        with mock.patch.object(file_ops, "_send2trash", fake):
            file_ops.delete_item(f, permanent=False)
        fake.assert_called_once_with(os.path.normpath(f))


class RunBatchTests(FileOpsTestCase):
    def test_continues_after_failure_and_collects_errors(self):
        write(os.path.join(self.src, "a.txt"))
        write(os.path.join(self.src, "c.txt"))
        paths = [
            os.path.join(self.src, "a.txt"),
            os.path.join(self.src, "missing.txt"),
            os.path.join(self.src, "c.txt"),
        ]
        result = file_ops.run_batch(paths, lambda p: file_ops.copy_item(p, self.dst))
        self.assertEqual(result.success_count, 2)
        self.assertEqual(len(result.failed), 1)
        self.assertEqual(result.failed[0][0], paths[1])
        self.assertFalse(result.cancelled)

    def test_cancel_stops_before_next_item(self):
        for name in ("a", "b", "c"):
            write(os.path.join(self.src, name))
        paths = [os.path.join(self.src, n) for n in ("a", "b", "c")]
        done = []

        def action(p):
            done.append(p)
            return p

        result = file_ops.run_batch(paths, action, is_cancelled=lambda: len(done) >= 1)
        self.assertTrue(result.cancelled)
        self.assertEqual(len(done), 1)

    def test_progress_is_reported_before_each_item(self):
        for name in ("a", "b"):
            write(os.path.join(self.src, name))
        paths = [os.path.join(self.src, n) for n in ("a", "b")]
        seen = []
        file_ops.run_batch(paths, lambda p: p, progress=lambda i, total, name: seen.append((i, total, name)))
        self.assertEqual(seen, [(0, 2, "a"), (1, 2, "b")])


class MiscTests(unittest.TestCase):
    def test_is_root(self):
        self.assertTrue(file_ops.is_root(os.path.abspath(os.sep)))
        self.assertFalse(file_ops.is_root(tempfile.gettempdir()))

    def test_format_size(self):
        self.assertEqual(file_ops.format_size(10), "10 bytes")
        self.assertEqual(file_ops.format_size(2048), "2.00 KB")
        self.assertEqual(file_ops.format_size(5 * 1024 ** 2), "5.00 MB")
        self.assertEqual(file_ops.format_size(3 * 1024 ** 3), "3.00 GB")



class CreateTests(FileOpsTestCase):
    def test_create_folder(self):
        p = file_ops.create_folder(self.dst)
        self.assertTrue(os.path.isdir(p))
        self.assertEqual(os.path.basename(p), "新しいフォルダ")

    def test_create_folder_unique_name(self):
        p1 = file_ops.create_folder(self.dst)
        p2 = file_ops.create_folder(self.dst)
        self.assertNotEqual(p1, p2)
        self.assertEqual(os.path.basename(p2), "新しいフォルダ (2)")
        self.assertTrue(os.path.isdir(p1))

    def test_create_text_file_is_empty(self):
        p = file_ops.create_text_file(self.dst)
        self.assertTrue(os.path.isfile(p))
        self.assertEqual(os.path.basename(p), "新しいテキストファイル.txt")
        self.assertEqual(read(p), "")

    def test_create_text_file_unique_name(self):
        file_ops.create_text_file(self.dst)
        p2 = file_ops.create_text_file(self.dst)
        self.assertEqual(os.path.basename(p2), "新しいテキストファイル (2).txt")

    def test_create_custom_name(self):
        p = file_ops.create_folder(self.dst, "作業用")
        self.assertEqual(os.path.basename(p), "作業用")

    def test_create_in_missing_dir(self):
        with self.assertRaises(FileNotFoundError):
            file_ops.create_folder(os.path.join(self.root, "nope"))
        with self.assertRaises(FileNotFoundError):
            file_ops.create_text_file(os.path.join(self.root, "nope"))

    def test_invalid_names_are_rejected(self):
        for bad in ("", "   ", ".", "..", "a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b", "name.", "CON", "con.txt", "LPT1", "aux.py"):
            with self.assertRaises(ValueError, msg=bad):
                file_ops.create_folder(self.dst, bad)
            with self.assertRaises(ValueError, msg=bad):
                file_ops.create_text_file(self.dst, bad)


class ChunkedCopyTests(FileOpsTestCase):
    def make_big(self, name="big.bin", size=3 * 1024 * 1024 + 123):
        p = os.path.join(self.src, name)
        with open(p, "wb") as f:
            f.write(os.urandom(size))
        return p

    def test_copy_file_content_and_progress(self):
        src = self.make_big()
        seen = []
        dest = file_ops.copy_item(src, self.dst, progress=lambda d, total: seen.append((d, total)))
        with open(src, "rb") as f:
            expected = f.read()
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), expected)
        self.assertEqual(seen[-1], (os.path.getsize(src), os.path.getsize(src)))

    def test_copy_preserves_mtime(self):
        src = self.make_big()
        os.utime(src, (1_600_000_000, 1_600_000_000))
        dest = file_ops.copy_item(src, self.dst)
        self.assertEqual(int(os.path.getmtime(dest)), 1_600_000_000)

    def test_cancel_leaves_no_file(self):
        src = self.make_big()
        calls = []

        def cancel_after_first():
            calls.append(1)
            return len(calls) > 1

        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.copy_item(src, self.dst, is_cancelled=cancel_after_first)
        self.assertEqual(os.listdir(self.dst), [])  # 一時ファイルも残らない

    def test_copy_folder_with_progress(self):
        write(os.path.join(self.src, "d", "a.txt"), "aaa")
        write(os.path.join(self.src, "d", "sub", "b.txt"), "bbb")
        seen = []
        dest = file_ops.copy_item(os.path.join(self.src, "d"), self.dst,
                                  progress=lambda d, total: seen.append((d, total)))
        self.assertEqual(read(os.path.join(dest, "a.txt")), "aaa")
        self.assertEqual(read(os.path.join(dest, "sub", "b.txt")), "bbb")
        self.assertEqual(seen[-1][0], seen[-1][1])

    def test_cancel_folder_copy_removes_partial(self):
        write(os.path.join(self.src, "d", "a.txt"), "aaa")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.copy_item(os.path.join(self.src, "d"), self.dst, is_cancelled=lambda: True)
        self.assertEqual(os.listdir(self.dst), [])

    def test_run_batch_mid_file_cancel_is_not_a_failure(self):
        src = self.make_big()
        result = file_ops.run_batch(
            [src],
            lambda p: file_ops.copy_item(p, self.dst, is_cancelled=lambda: True),
        )
        self.assertTrue(result.cancelled)
        self.assertEqual(result.failed, [])
        self.assertEqual(result.success_count, 0)




class V111RegressionTests(unittest.TestCase):
    """v1.1.1 の修正に対する回帰テスト。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ngf-test-111-")

    def tearDown(self):
        for root, dirs, files in os.walk(self.tmp):
            for name in dirs + files:
                try:
                    os.chmod(os.path.join(root, name), 0o755)
                except OSError:
                    pass
        file_ops._rmtree(self.tmp) if os.path.exists(self.tmp) else None

    def test_format_size_boundaries(self):
        self.assertEqual(file_ops.format_size(0), "0 bytes")
        self.assertEqual(file_ops.format_size(1023), "1023 bytes")
        self.assertEqual(file_ops.format_size(1024), "1.00 KB")
        self.assertEqual(file_ops.format_size(1024 ** 2), "1.00 MB")
        self.assertEqual(file_ops.format_size(1024 ** 3), "1.00 GB")

    def test_validate_name_length(self):
        self.assertEqual(file_ops.validate_item_name("a" * 255), "a" * 255)
        with self.assertRaises(ValueError):
            file_ops.validate_item_name("a" * 256)

    def test_delete_readonly_file(self):
        p = os.path.join(self.tmp, "ro.txt")
        with open(p, "w") as f:
            f.write("x")
        os.chmod(p, 0o444)
        file_ops.delete_item(p, permanent=True)
        self.assertFalse(os.path.exists(p))

    def test_delete_readonly_tree(self):
        d = os.path.join(self.tmp, "tree")
        sub = os.path.join(d, "sub")
        os.makedirs(sub)
        p = os.path.join(sub, "ro.txt")
        with open(p, "w") as f:
            f.write("x")
        os.chmod(p, 0o444)
        os.chmod(sub, 0o555)
        file_ops.delete_item(d, permanent=True)
        self.assertFalse(os.path.exists(d))



class ConflictPolicyTests(FileOpsTestCase):
    """v1.2.0: 名前衝突時のポリシー (置換 / スキップ / 両方残す / マージ)。"""

    def test_copy_default_keeps_both(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.copy_item(os.path.join(self.src, "a.txt"), self.dst)
        self.assertEqual(os.path.basename(dest), "a (2).txt")

    def test_copy_overwrite_replaces_file(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.copy_item(
            os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_OVERWRITE
        )
        self.assertEqual(dest, os.path.join(self.dst, "a.txt"))
        self.assertEqual(read(dest), "new")

    def test_copy_overwrite_replaces_folder(self):
        write(os.path.join(self.src, "d", "new.txt"), "new")
        write(os.path.join(self.dst, "d", "old.txt"), "old")
        dest = file_ops.copy_item(
            os.path.join(self.src, "d"), self.dst, on_conflict=file_ops.CONFLICT_OVERWRITE
        )
        self.assertTrue(os.path.exists(os.path.join(dest, "new.txt")))
        self.assertFalse(os.path.exists(os.path.join(dest, "old.txt")))

    def test_copy_skip_raises_and_copies_nothing(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        with self.assertRaises(file_ops.ItemSkipped):
            file_ops.copy_item(
                os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_SKIP
            )
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    def test_copy_skip_without_conflict_works(self):
        write(os.path.join(self.src, "a.txt"), "new")
        dest = file_ops.copy_item(
            os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_SKIP
        )
        self.assertEqual(read(dest), "new")

    def test_copy_into_same_folder_never_overwrites_itself(self):
        p = os.path.join(self.src, "a.txt")
        write(p, "hello")
        dest = file_ops.copy_item(p, self.src, on_conflict=file_ops.CONFLICT_OVERWRITE)
        self.assertEqual(read(p), "hello")
        self.assertEqual(read(dest), "hello")
        self.assertNotEqual(dest, p)

    def test_copy_merge_folders(self):
        write(os.path.join(self.src, "d", "a.txt"), "from-src")
        write(os.path.join(self.src, "d", "sub", "c.txt"), "deep")
        write(os.path.join(self.dst, "d", "a.txt"), "from-dst")
        write(os.path.join(self.dst, "d", "b.txt"), "keep")
        dest = file_ops.copy_item(
            os.path.join(self.src, "d"), self.dst, on_conflict=file_ops.CONFLICT_MERGE
        )
        self.assertEqual(dest, os.path.join(self.dst, "d"))
        self.assertEqual(read(os.path.join(dest, "a.txt")), "from-src")  # 中のファイルは上書き
        self.assertEqual(read(os.path.join(dest, "b.txt")), "keep")      # 宛先だけのファイルは残る
        self.assertEqual(read(os.path.join(dest, "sub", "c.txt")), "deep")

    def test_merge_policy_on_files_falls_back_to_overwrite(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.copy_item(
            os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_MERGE
        )
        self.assertEqual(read(dest), "new")

    def test_move_overwrite(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        dest = file_ops.move_item(
            os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_OVERWRITE
        )
        self.assertEqual(read(dest), "new")
        self.assertFalse(os.path.exists(os.path.join(self.src, "a.txt")))

    def test_move_skip_keeps_source(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        with self.assertRaises(file_ops.ItemSkipped):
            file_ops.move_item(
                os.path.join(self.src, "a.txt"), self.dst, on_conflict=file_ops.CONFLICT_SKIP
            )
        self.assertTrue(os.path.exists(os.path.join(self.src, "a.txt")))
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    def test_move_merge_folders(self):
        write(os.path.join(self.src, "d", "a.txt"), "from-src")
        write(os.path.join(self.dst, "d", "b.txt"), "keep")
        dest = file_ops.move_item(
            os.path.join(self.src, "d"), self.dst, on_conflict=file_ops.CONFLICT_MERGE
        )
        self.assertEqual(read(os.path.join(dest, "a.txt")), "from-src")
        self.assertEqual(read(os.path.join(dest, "b.txt")), "keep")
        self.assertFalse(os.path.exists(os.path.join(self.src, "d")))

    def test_chunked_copy_overwrite_for_big_file(self):
        src = os.path.join(self.src, "big.bin")
        with open(src, "wb") as f:
            f.write(os.urandom(2 * 1024 * 1024 + 7))
        write(os.path.join(self.dst, "big.bin"), "old")
        seen = []
        dest = file_ops.copy_item(
            src,
            self.dst,
            progress=lambda d, t: seen.append((d, t)),
            on_conflict=file_ops.CONFLICT_OVERWRITE,
        )
        self.assertEqual(dest, os.path.join(self.dst, "big.bin"))
        self.assertEqual(os.path.getsize(dest), 2 * 1024 * 1024 + 7)
        self.assertEqual(seen[-1], (2 * 1024 * 1024 + 7, 2 * 1024 * 1024 + 7))

    def test_run_batch_records_skips_separately(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.src, "b.txt"), "bee")
        write(os.path.join(self.dst, "a.txt"), "old")
        paths = [os.path.join(self.src, "a.txt"), os.path.join(self.src, "b.txt")]
        result = file_ops.run_batch(
            paths,
            lambda p: file_ops.copy_item(p, self.dst, on_conflict=file_ops.CONFLICT_SKIP),
        )
        self.assertEqual(result.skipped, [paths[0]])
        self.assertEqual(result.failed, [])
        self.assertEqual(result.success_count, 1)


class FolderSizeTests(FileOpsTestCase):
    def test_folder_total_size_sums_recursively(self):
        write(os.path.join(self.src, "d", "a.txt"), "12345")
        write(os.path.join(self.src, "d", "sub", "b.txt"), "123")
        self.assertEqual(file_ops.folder_total_size(os.path.join(self.src, "d")), 8)

    def test_folder_total_size_empty_folder(self):
        os.makedirs(os.path.join(self.src, "empty"))
        self.assertEqual(file_ops.folder_total_size(os.path.join(self.src, "empty")), 0)


class ZipTests(FileOpsTestCase):
    """v1.2.0: ZIP 圧縮 / 展開。"""

    def test_create_and_extract_file(self):
        write(os.path.join(self.src, "a.txt"), "hello zip")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        self.assertEqual(os.path.basename(archive), "a.zip")
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        created = file_ops.extract_zip(archive, out)
        self.assertEqual(created, [os.path.join(out, "a.txt")])
        self.assertEqual(read(os.path.join(out, "a.txt")), "hello zip")

    def test_create_zip_folder_recursion_and_name(self):
        write(os.path.join(self.src, "d", "x.txt"), "x")
        write(os.path.join(self.src, "d", "sub", "y.txt"), "y")
        archive = file_ops.create_zip([os.path.join(self.src, "d")], self.dst)
        self.assertEqual(os.path.basename(archive), "d.zip")
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        created = file_ops.extract_zip(archive, out)
        self.assertEqual(created, [os.path.join(out, "d")])
        self.assertEqual(read(os.path.join(out, "d", "sub", "y.txt")), "y")

    def test_create_zip_multiple_items(self):
        write(os.path.join(self.src, "a.txt"), "a")
        write(os.path.join(self.src, "b.txt"), "b")
        archive = file_ops.create_zip(
            [os.path.join(self.src, "a.txt"), os.path.join(self.src, "b.txt")], self.dst
        )
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        file_ops.extract_zip(archive, out)
        self.assertEqual(read(os.path.join(out, "a.txt")), "a")
        self.assertEqual(read(os.path.join(out, "b.txt")), "b")

    def test_create_zip_avoids_overwrite(self):
        write(os.path.join(self.src, "a.txt"), "a")
        first = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        second = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        self.assertNotEqual(first, second)
        self.assertEqual(os.path.basename(second), "a (2).zip")

    def test_create_zip_custom_name(self):
        write(os.path.join(self.src, "a.txt"), "a")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst, archive_name="まとめ")
        self.assertEqual(os.path.basename(archive), "まとめ.zip")

    def test_create_zip_empty_paths(self):
        with self.assertRaises(ValueError):
            file_ops.create_zip([], self.dst)

    def test_create_zip_cancel_removes_partial(self):
        write(os.path.join(self.src, "a.txt"), "a")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.create_zip(
                [os.path.join(self.src, "a.txt")], self.dst, is_cancelled=lambda: True
            )
        self.assertEqual(os.listdir(self.dst), [])

    def test_create_zip_progress_reaches_total(self):
        write(os.path.join(self.src, "a.txt"), "12345")
        seen = []
        file_ops.create_zip(
            [os.path.join(self.src, "a.txt")], self.dst, progress=lambda d, t: seen.append((d, t))
        )
        self.assertEqual(seen[-1], (5, 5))

    def test_extract_blocks_zip_slip(self):
        import zipfile

        evil = os.path.join(self.root, "evil.zip")
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("../escape.txt", "bad")
            zf.writestr("ok.txt", "good")
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        created = file_ops.extract_zip(evil, out)
        self.assertEqual(created, [os.path.join(out, "ok.txt")])
        self.assertFalse(os.path.exists(os.path.join(self.root, "escape.txt")))
        self.assertEqual(read(os.path.join(out, "ok.txt")), "good")

    def test_extract_skips_existing_file_by_default(self):
        # v1.9.1: 無確認上書きをやめ、既定は既存ファイルを残す (安全側)
        write(os.path.join(self.src, "a.txt"), "new")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        write(os.path.join(self.dst, "a.txt"), "old")
        file_ops.extract_zip(archive, self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    def test_extract_overwrites_existing_file_when_confirmed(self):
        write(os.path.join(self.src, "a.txt"), "new")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        write(os.path.join(self.dst, "a.txt"), "old")
        file_ops.extract_zip(
            archive, self.dst, on_conflict=file_ops.ZIP_CONFLICT_OVERWRITE
        )
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "new")
    def test_extract_bad_crc_keeps_existing_file(self):
        import zipfile

        archive = os.path.join(self.root, "bad.zip")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("a.txt", "hello zip world")
        with open(archive, "rb") as f:
            data = bytearray(f.read())
        pos = data.index(b"hello zip world")
        data[pos] ^= 0xFF  # 保存データを壊して CRC 不一致にする
        with open(archive, "wb") as f:
            f.write(data)
        write(os.path.join(self.dst, "a.txt"), "old")
        with self.assertRaises(zipfile.BadZipFile):
            file_ops.extract_zip(archive, self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertEqual(os.listdir(self.dst), ["a.txt"])  # 一時フォルダも残らない

    def test_extract_cancel_keeps_destination_untouched(self):
        write(os.path.join(self.src, "a.txt"), "new-a")
        write(os.path.join(self.src, "b.txt"), "new-b")
        archive = file_ops.create_zip(
            [os.path.join(self.src, "a.txt"), os.path.join(self.src, "b.txt")], self.root
        )
        write(os.path.join(self.dst, "a.txt"), "old")
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return calls["n"] > 2

        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.extract_zip(archive, self.dst, is_cancelled=cancelled)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertFalse(os.path.exists(os.path.join(self.dst, "b.txt")))
        self.assertEqual(os.listdir(self.dst), ["a.txt"])



class ArchiveBrowseTests(FileOpsTestCase):
    """v1.3.0: ZIP の中身の参照 (アーカイブ表示用)。"""

    def _make_archive(self):
        import zipfile

        archive = os.path.join(self.root, "sample.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("root.txt", "root-content")
            zf.writestr("sub/inner.txt", "inner-content")
            zf.writestr("sub/deep/deeper.txt", "deep-content")
            zf.writestr("sub2/other.txt", "other")
            zf.writestr("emptydir/", "")
        return archive

    def test_list_root_level(self):
        entries = file_ops.list_zip_entries(self._make_archive())
        by_name = {e.name: e for e in entries}
        self.assertEqual(set(by_name), {"root.txt", "sub", "sub2", "emptydir"})
        self.assertFalse(by_name["root.txt"].is_dir)
        self.assertEqual(by_name["root.txt"].size, len("root-content"))
        self.assertEqual(by_name["root.txt"].inner_path, "root.txt")
        self.assertIsNotNone(by_name["root.txt"].modified)
        for folder in ("sub", "sub2", "emptydir"):
            self.assertTrue(by_name[folder].is_dir)
            self.assertEqual(by_name[folder].size, 0)
        # フォルダが先頭に来る
        self.assertTrue(entries[0].is_dir)

    def test_list_implicit_folders(self):
        import zipfile

        archive = os.path.join(self.root, "implicit.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a/b/c.txt", "c")  # フォルダ項目なしで深いパスだけ入れる
        entries = file_ops.list_zip_entries(archive)
        self.assertEqual([(e.name, e.is_dir) for e in entries], [("a", True)])
        entries = file_ops.list_zip_entries(archive, "a")
        self.assertEqual([(e.name, e.is_dir) for e in entries], [("b", True)])
        entries = file_ops.list_zip_entries(archive, "a/b")
        self.assertEqual([(e.name, e.is_dir, e.inner_path) for e in entries], [("c.txt", False, "a/b/c.txt")])

    def test_list_subfolder(self):
        entries = file_ops.list_zip_entries(self._make_archive(), "sub")
        by_name = {e.name: e for e in entries}
        self.assertEqual(set(by_name), {"inner.txt", "deep"})
        self.assertEqual(by_name["inner.txt"].inner_path, "sub/inner.txt")
        self.assertTrue(by_name["deep"].is_dir)
        entries = file_ops.list_zip_entries(self._make_archive(), "sub/deep")
        self.assertEqual([e.name for e in entries], ["deeper.txt"])

    def test_list_missing_dir_returns_empty(self):
        self.assertEqual(file_ops.list_zip_entries(self._make_archive(), "nope"), [])

    def test_list_rejects_traversal(self):
        with self.assertRaises(ValueError):
            file_ops.list_zip_entries(self._make_archive(), "../outside")

    def test_extract_single_entry(self):
        archive = self._make_archive()
        out = os.path.join(self.root, "one")
        os.makedirs(out)
        path = file_ops.extract_zip_entry(archive, "sub/inner.txt", out)
        self.assertEqual(path, os.path.join(out, "sub", "inner.txt"))
        self.assertEqual(read(path), "inner-content")
    def test_extract_entry_overwrites_existing_file(self):
        archive = self._make_archive()
        out = os.path.join(self.root, "one")
        write(os.path.join(out, "sub", "inner.txt"), "old")
        path = file_ops.extract_zip_entry(archive, "sub/inner.txt", out)
        self.assertEqual(read(path), "inner-content")
        leftovers = [n for n in os.listdir(os.path.join(out, "sub")) if n.startswith(".ngf-")]
        self.assertEqual(leftovers, [])  # 一時ファイルが残らない

    def test_extract_entry_bad_crc_keeps_existing_file(self):
        import zipfile

        archive = os.path.join(self.root, "bad1.zip")
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("a.txt", "hello zip world")
        with open(archive, "rb") as f:
            data = bytearray(f.read())
        pos = data.index(b"hello zip world")
        data[pos] ^= 0xFF  # 保存データを壊して CRC 不一致にする
        with open(archive, "wb") as f:
            f.write(data)
        write(os.path.join(self.dst, "a.txt"), "old")
        with self.assertRaises(zipfile.BadZipFile):
            file_ops.extract_zip_entry(archive, "a.txt", self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertEqual(os.listdir(self.dst), ["a.txt"])

    def test_extract_single_entry_default_temp(self):
        path = file_ops.extract_zip_entry(self._make_archive(), "root.txt")
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(read(path), "root-content")

    def test_extract_missing_entry(self):
        with self.assertRaises(FileNotFoundError):
            file_ops.extract_zip_entry(self._make_archive(), "sub/nope.txt", self.dst)

    def test_extract_rejects_traversal(self):
        archive = self._make_archive()
        with self.assertRaises(ValueError):
            file_ops.extract_zip_entry(archive, "../escape.txt", self.dst)
        self.assertFalse(os.path.exists(os.path.join(self.root, "escape.txt")))


class HashTests(FileOpsTestCase):
    """v1.3.0: ハッシュ計算と照合。"""

    def _write_bytes(self, name, data: bytes):
        path = os.path.join(self.src, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_known_vectors_abc(self):
        path = self._write_bytes("abc.bin", b"abc")
        self.assertEqual(file_ops.compute_file_hash(path, "md5"), "900150983cd24fb0d6963f7d28e17f72")
        self.assertEqual(file_ops.compute_file_hash(path, "sha1"), "a9993e364706816aba3e25717850c26c9cd0d89d")
        self.assertEqual(
            file_ops.compute_file_hash(path, "sha256"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(
            file_ops.compute_file_hash(path, "sha512"),
            "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
            "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f",
        )

    def test_known_vectors_empty(self):
        path = self._write_bytes("empty.bin", b"")
        self.assertEqual(file_ops.compute_file_hash(path, "md5"), "d41d8cd98f00b204e9800998ecf8427e")
        self.assertEqual(
            file_ops.compute_file_hash(path, "sha256"),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )

    def test_default_algorithm_is_sha256(self):
        path = self._write_bytes("abc.bin", b"abc")
        self.assertEqual(file_ops.compute_file_hash(path), file_ops.compute_file_hash(path, "sha256"))

    def test_progress_reaches_total(self):
        path = self._write_bytes("data.bin", b"12345")
        seen = []
        file_ops.compute_file_hash(path, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(seen[-1], (5, 5))

    def test_progress_for_empty_file(self):
        path = self._write_bytes("empty.bin", b"")
        seen = []
        file_ops.compute_file_hash(path, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(seen, [(0, 0)])

    def test_cancel_raises(self):
        path = self._write_bytes("data.bin", b"12345")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.compute_file_hash(path, is_cancelled=lambda: True)

    def test_unknown_algorithm(self):
        path = self._write_bytes("data.bin", b"x")
        with self.assertRaises(ValueError):
            file_ops.compute_file_hash(path, "no-such-algorithm")

    def test_hash_matches_ignores_case_and_whitespace(self):
        digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        self.assertTrue(file_ops.hash_matches(digest, digest.upper()))
        self.assertTrue(file_ops.hash_matches(digest, "  " + digest + "\n"))
        self.assertTrue(file_ops.hash_matches(digest, digest[:32] + " " + digest[32:]))

    def test_hash_matches_rejects_wrong_and_empty(self):
        digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        self.assertFalse(file_ops.hash_matches(digest, "0" * 64))
        self.assertFalse(file_ops.hash_matches(digest, ""))
        self.assertFalse(file_ops.hash_matches(digest, "   \n"))



class SafetyFixTests(FileOpsTestCase):
    """v1.9.1: 外部レビュー指摘の安全性修正の回帰テスト。"""

    # --- 修正1: 置換コピー / 移動の中断で既存の宛先が消えない ---
    def test_overwrite_copy_cancel_keeps_existing_dest(self):
        write(os.path.join(self.src, "a.txt"), "new-content")
        write(os.path.join(self.dst, "a.txt"), "old-content")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.copy_item(
                os.path.join(self.src, "a.txt"),
                self.dst,
                is_cancelled=lambda: True,
                on_conflict=file_ops.CONFLICT_OVERWRITE,
            )
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old-content")
        self.assertEqual(sorted(os.listdir(self.dst)), ["a.txt"])  # 一時物も残らない

    def test_overwrite_folder_copy_cancel_keeps_existing_dest(self):
        write(os.path.join(self.src, "d", "new.txt"), "new")
        write(os.path.join(self.dst, "d", "old.txt"), "old")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.copy_item(
                os.path.join(self.src, "d"),
                self.dst,
                is_cancelled=lambda: True,
                on_conflict=file_ops.CONFLICT_OVERWRITE,
            )
        self.assertEqual(read(os.path.join(self.dst, "d", "old.txt")), "old")
        self.assertEqual(sorted(os.listdir(self.dst)), ["d"])

    def test_overwrite_copy_type_change_file_over_folder(self):
        write(os.path.join(self.src, "a"), "file-content")
        write(os.path.join(self.dst, "a", "inner.txt"), "old")
        dest = file_ops.copy_item(
            os.path.join(self.src, "a"),
            self.dst,
            on_conflict=file_ops.CONFLICT_OVERWRITE,
        )
        self.assertTrue(os.path.isfile(dest))
        self.assertEqual(read(dest), "file-content")
        self.assertEqual(sorted(os.listdir(self.dst)), ["a"])

    def test_overwrite_copy_type_change_folder_over_file(self):
        write(os.path.join(self.src, "d", "new.txt"), "new")
        write(os.path.join(self.dst, "d"), "old-file")
        dest = file_ops.copy_item(
            os.path.join(self.src, "d"),
            self.dst,
            on_conflict=file_ops.CONFLICT_OVERWRITE,
        )
        self.assertTrue(os.path.isdir(dest))
        self.assertEqual(read(os.path.join(dest, "new.txt")), "new")
        self.assertEqual(sorted(os.listdir(self.dst)), ["d"])

    def test_overwrite_move_cancel_keeps_dest_and_source(self):
        write(os.path.join(self.src, "a.txt"), "new")
        write(os.path.join(self.dst, "a.txt"), "old")
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.move_item(
                os.path.join(self.src, "a.txt"),
                self.dst,
                is_cancelled=lambda: True,
                on_conflict=file_ops.CONFLICT_OVERWRITE,
            )
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")
        self.assertEqual(read(os.path.join(self.src, "a.txt")), "new")

    def test_overwrite_move_folder_replaces_and_removes_source(self):
        write(os.path.join(self.src, "d", "new.txt"), "new")
        write(os.path.join(self.dst, "d", "old.txt"), "old")
        dest = file_ops.move_item(
            os.path.join(self.src, "d"),
            self.dst,
            on_conflict=file_ops.CONFLICT_OVERWRITE,
        )
        self.assertEqual(read(os.path.join(dest, "new.txt")), "new")
        self.assertFalse(os.path.exists(os.path.join(dest, "old.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.src, "d")))
        self.assertEqual(sorted(os.listdir(self.dst)), ["d"])

    def test_swap_failure_restores_existing_dest(self):
        # 差し替え自体が失敗したら退避した既存項目が戻る
        write(os.path.join(self.dst, "a.txt"), "old")
        staged = os.path.join(self.dst, "staged.txt")
        write(staged, "new")
        real_rename = os.rename
        calls = {"n": 0}

        def flaky_rename(src_path, dst_path):
            calls["n"] += 1
            if calls["n"] == 2:  # 退避の次 (本体の差し替え) で失敗させる
                raise OSError("simulated failure")
            return real_rename(src_path, dst_path)

        with mock.patch.object(file_ops.os, "rename", side_effect=flaky_rename):
            with self.assertRaises(OSError):
                file_ops._swap_into_place(staged, os.path.join(self.dst, "a.txt"))
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    # --- 修正2: ZIP 展開の衝突検出とスキップ ---
    def _make_zip(self, entries):
        import zipfile

        archive = os.path.join(self.root, "sample.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            for name, content in entries:
                zf.writestr(name, content)
        return archive

    def test_find_zip_extract_conflicts(self):
        archive = self._make_zip(
            [("a.txt", "new"), ("d/b.txt", "new"), ("c.txt", "new")]
        )
        write(os.path.join(self.dst, "a.txt"), "old")
        os.makedirs(os.path.join(self.dst, "d"))
        self.assertEqual(
            file_ops.find_zip_extract_conflicts(archive, self.dst), ["a.txt"]
        )

    def test_find_zip_extract_conflicts_type_mismatch(self):
        archive = self._make_zip([("d/b.txt", "new")])
        write(os.path.join(self.dst, "d"), "file-not-folder")
        self.assertEqual(
            file_ops.find_zip_extract_conflicts(archive, self.dst), ["d/b.txt"]
        )

    def test_extract_skip_keeps_existing_and_extracts_rest(self):
        archive = self._make_zip([("a.txt", "new-a"), ("b.txt", "new-b")])
        write(os.path.join(self.dst, "a.txt"), "old-a")
        file_ops.extract_zip(archive, self.dst)  # 既定はスキップ
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old-a")
        self.assertEqual(read(os.path.join(self.dst, "b.txt")), "new-b")

    def test_extract_overwrite_type_mismatch(self):
        archive = self._make_zip([("a.txt", "new")])
        write(os.path.join(self.dst, "a.txt", "inner.txt"), "old")
        file_ops.extract_zip(
            archive, self.dst, on_conflict=file_ops.ZIP_CONFLICT_OVERWRITE
        )
        self.assertTrue(os.path.isfile(os.path.join(self.dst, "a.txt")))
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "new")

    def test_extract_invalid_on_conflict_raises(self):
        archive = self._make_zip([("a.txt", "new")])
        with self.assertRaises(ValueError):
            file_ops.extract_zip(archive, self.dst, on_conflict="bogus")

    # --- 修正3: NTFS 付随データ (ADS) ---
    def test_list_named_streams_empty_off_windows(self):
        if os.name == "nt":
            self.skipTest("Windows では実ストリームを見るため対象外")
        write(os.path.join(self.src, "a.txt"), "x")
        self.assertEqual(
            file_ops.list_named_streams(os.path.join(self.src, "a.txt")), []
        )
        self.assertEqual(
            file_ops.find_items_with_named_streams([self.src]), []
        )

    def test_copy_named_streams_copies_stream_content(self):
        # Linux では "file:meta:$DATA" がそのまま別ファイルになることを利用し、
        # ストリーム一覧をモックしてコピー処理自体を検証する
        src = os.path.join(self.src, "a.txt")
        write(src, "body")
        write(src + ":meta:$DATA", "stream-data")
        dest = os.path.join(self.dst, "a.txt")
        write(dest, "body")
        with mock.patch.object(
            file_ops, "list_named_streams", return_value=[":meta:$DATA"]
        ):
            file_ops._copy_named_streams(src, dest)
        self.assertEqual(read(dest + ":meta:$DATA"), "stream-data")
        # コピー経路 (_copy_file_chunked) からも呼ばれることを確認する
        # (Linux ではストリームが別ファイルになり rename で付いてこないため、
        #  呼び出し自体をモックで見る。実機 Windows では付随して移動する)
        with mock.patch.object(file_ops, "_copy_named_streams") as mocked:
            file_ops.copy_item(src, self.dst, on_conflict=file_ops.CONFLICT_OVERWRITE)
        mocked.assert_called_once()

    def test_copy_named_streams_failure_keeps_existing_dest(self):
        src = os.path.join(self.src, "a.txt")
        write(src, "new-body")
        write(os.path.join(self.dst, "a.txt"), "old-body")
        # ストリームが読めない状況 (存在しないストリーム名) を作る
        with mock.patch.object(
            file_ops, "list_named_streams", return_value=[":missing:$DATA"]
        ):
            with self.assertRaises(OSError):
                file_ops.copy_item(
                    src, self.dst, on_conflict=file_ops.CONFLICT_OVERWRITE
                )
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old-body")
        self.assertEqual(sorted(os.listdir(self.dst)), ["a.txt"])




class ZipSecurityTests(FileOpsTestCase):
    """v1.3.0 セキュリティ修正: ZIP 展開のリンク経由脱出と ZIP 爆弾対策。"""

    def _make_zip(self, name, entries):
        import zipfile

        archive = os.path.join(self.root, name)
        with zipfile.ZipFile(archive, "w") as zf:
            for arcname, data in entries:
                zf.writestr(arcname, data)
        return archive

    def test_extract_does_not_follow_symlink_to_outside(self):
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        os.symlink(outside, os.path.join(out, "link"))
        archive = self._make_zip("link.zip", [("link/evil.txt", "bad"), ("ok.txt", "good")])
        created = file_ops.extract_zip(archive, out)
        self.assertFalse(os.path.exists(os.path.join(outside, "evil.txt")))
        self.assertEqual(created, [os.path.join(out, "ok.txt")])
        self.assertEqual(read(os.path.join(out, "ok.txt")), "good")

    def test_extract_into_destination_reached_via_symlink(self):
        real_dest = os.path.join(self.root, "real_out")
        os.makedirs(real_dest)
        link_dest = os.path.join(self.root, "link_out")
        os.symlink(real_dest, link_dest)
        write(os.path.join(self.src, "a.txt"), "hello")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        file_ops.extract_zip(archive, link_dest)
        self.assertEqual(read(os.path.join(real_dest, "a.txt")), "hello")

    def test_extract_entry_does_not_follow_symlink_to_outside(self):
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        dest = os.path.join(self.root, "dest")
        os.makedirs(dest)
        os.symlink(outside, os.path.join(dest, "link"))
        archive = self._make_zip("link.zip", [("link/evil.txt", "bad")])
        with self.assertRaises(ValueError):
            file_ops.extract_zip_entry(archive, "link/evil.txt", dest)
        self.assertFalse(os.path.exists(os.path.join(outside, "evil.txt")))

    def test_extract_rejects_too_many_entries(self):
        archive = self._make_zip("many.zip", [("a.txt", "a"), ("b.txt", "b")])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_ENTRIES", 1):
            with self.assertRaises(ValueError):
                file_ops.extract_zip(archive, out)
        self.assertEqual(os.listdir(out), [])

    def test_extract_rejects_when_declared_total_exceeds_free_space(self):
        archive = self._make_zip("big.zip", [("a.txt", "x" * 100)])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            with self.assertRaises(ValueError):
                file_ops.extract_zip(archive, out)
        self.assertEqual(os.listdir(out), [])

    def test_extract_rejects_entry_over_file_size_cap(self):
        archive = self._make_zip("cap.zip", [("a.txt", "x" * 100)])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_FILE_SIZE", 10):
            with self.assertRaises(ValueError) as ctx:
                file_ops.extract_zip(archive, out)
        self.assertIn("100 bytes > 上限 10 bytes", str(ctx.exception))
        self.assertEqual(os.listdir(out), [])

    def test_extract_rejects_total_over_total_size_cap(self):
        archive = self._make_zip(
            "totalcap.zip", [("a.txt", "x" * 60), ("b.txt", "y" * 60)]
        )
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_TOTAL_SIZE", 100):
            with self.assertRaises(ValueError):
                file_ops.extract_zip(archive, out)
        self.assertEqual(os.listdir(out), [])

    def test_extract_entry_rejects_over_file_size_cap(self):
        archive = self._make_zip("entrycap.zip", [("a.txt", "x" * 100)])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_FILE_SIZE", 10):
            with self.assertRaises(ValueError):
                file_ops.extract_zip_entry(archive, "a.txt", out)
        self.assertEqual(os.listdir(out), [])

    def test_extract_within_size_caps_still_works(self):
        archive = self._make_zip("small.zip", [("a.txt", "hello")])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_FILE_SIZE", 100), \
                mock.patch.object(file_ops, "MAX_ZIP_TOTAL_SIZE", 100):
            created = file_ops.extract_zip(archive, out)
            self.assertEqual(created, [os.path.join(out, "a.txt")])
            self.assertEqual(read(os.path.join(out, "a.txt")), "hello")
            single = os.path.join(self.root, "single")
            os.makedirs(single)
            result = file_ops.extract_zip_entry(archive, "a.txt", single)
            self.assertEqual(read(result), "hello")

    def test_evaluate_normal_zip_needs_no_warning(self):
        archive = self._make_zip("normal.zip", [("a.txt", "hello"), ("b.txt", "world")])
        result = file_ops.evaluate_zip_archive(archive, self.dst)
        self.assertFalse(result.needs_warning)
        self.assertEqual(result.reasons, [])
        self.assertEqual(result.entry_count, 2)
        self.assertEqual(result.total_size, 10)
        self.assertEqual(result.largest_size, 5)
        self.assertGreater(result.archive_size, 0)

    def test_evaluate_detects_high_ratio(self):
        import zipfile

        archive = os.path.join(self.root, "ratio.zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("zeros.bin", b"\0" * 10_000_000)
        with mock.patch.object(file_ops, "WARN_ZIP_RATIO_TOTAL_SIZE", 1000):
            result = file_ops.evaluate_zip_archive(archive)
        self.assertIn(file_ops.ZIP_WARN_RATIO, result.reasons)
        self.assertGreaterEqual(result.ratio, file_ops.WARN_ZIP_RATIO)

    def test_evaluate_detects_too_many_entries_and_total(self):
        archive = self._make_zip("many.zip", [("a.txt", "x" * 60), ("b.txt", "y" * 60)])
        with mock.patch.object(file_ops, "MAX_ZIP_ENTRIES", 1), \
                mock.patch.object(file_ops, "MAX_ZIP_TOTAL_SIZE", 100):
            result = file_ops.evaluate_zip_archive(archive)
        self.assertIn(file_ops.ZIP_WARN_ENTRIES, result.reasons)
        self.assertIn(file_ops.ZIP_WARN_TOTAL, result.reasons)

    def test_evaluate_detects_free_space_shortage(self):
        archive = self._make_zip("big.zip", [("a.txt", "x" * 100)])
        with mock.patch.object(file_ops.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            result = file_ops.evaluate_zip_archive(archive, self.dst)
        self.assertIn(file_ops.ZIP_WARN_FREE_SPACE, result.reasons)
        self.assertTrue(result.exceeds_free_space)
        self.assertEqual(result.free_space, 10)

    def test_evaluate_entry_over_file_size_cap(self):
        archive = self._make_zip("entry.zip", [("a.txt", "x" * 100)])
        with mock.patch.object(file_ops, "MAX_ZIP_FILE_SIZE", 10):
            result = file_ops.evaluate_zip_entry(archive, "a.txt", self.dst)
        self.assertIn(file_ops.ZIP_WARN_FILE_SIZE, result.reasons)
        self.assertEqual(result.total_size, 100)
        self.assertEqual(result.display_name, "a.txt")

    def test_extract_allow_oversize_bypasses_caps(self):
        archive = self._make_zip(
            "oversize.zip", [("a.txt", "x" * 60), ("b.txt", "y" * 60)]
        )
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops, "MAX_ZIP_ENTRIES", 1), \
                mock.patch.object(file_ops, "MAX_ZIP_FILE_SIZE", 10), \
                mock.patch.object(file_ops, "MAX_ZIP_TOTAL_SIZE", 100):
            with self.assertRaises(ValueError):
                file_ops.extract_zip(archive, out)
            created = file_ops.extract_zip(archive, out, allow_oversize=True)
            self.assertEqual(len(created), 2)
            single = os.path.join(self.root, "single")
            os.makedirs(single)
            with self.assertRaises(ValueError):
                file_ops.extract_zip_entry(archive, "a.txt", single)
            result = file_ops.extract_zip_entry(
                archive, "a.txt", single, allow_oversize=True
            )
            self.assertEqual(read(result), "x" * 60)

    def test_extract_allow_oversize_still_checks_free_space(self):
        archive = self._make_zip("big.zip", [("a.txt", "x" * 100)])
        out = os.path.join(self.root, "out")
        os.makedirs(out)
        with mock.patch.object(file_ops.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            with self.assertRaises(ValueError):
                file_ops.extract_zip(archive, out, allow_oversize=True)
            with self.assertRaises(ValueError):
                file_ops.extract_zip_entry(archive, "a.txt", out, allow_oversize=True)
        self.assertEqual(os.listdir(out), [])

    def test_copy_zip_entry_guard_rejects_oversized_stream(self):
        import io

        with self.assertRaises(ValueError):
            file_ops._copy_zip_entry(io.BytesIO(b"x" * 10), io.BytesIO(), 5, None)
        out = io.BytesIO()
        written = file_ops._copy_zip_entry(io.BytesIO(b"12345"), out, 5, None)
        self.assertEqual(written, 5)
        self.assertEqual(out.getvalue(), b"12345")


class BatchRenameTests(FileOpsTestCase):
    """一括リネームのロールバック (v1.9.3)。"""

    def _make_files(self, names):
        paths = []
        for name in names:
            path = os.path.join(self.src, name)
            write(path, name)
            paths.append(path)
        return paths

    def test_batch_rename_success_and_swap(self):
        a, b = self._make_files(["a.txt", "b.txt"])
        result = file_ops.batch_rename([(a, b), (b, a)])  # 名前の入れ替え
        self.assertEqual(len(result), 2)
        self.assertEqual(read(a), "b.txt")
        self.assertEqual(read(b), "a.txt")
        self.assertEqual(sorted(os.listdir(self.src)), ["a.txt", "b.txt"])

    def test_batch_rename_phase1_failure_rolls_back(self):
        paths = self._make_files(["a.txt", "b.txt", "c.txt"])
        pairs = [(p, os.path.join(self.src, "new-" + os.path.basename(p))) for p in paths]
        calls = {"n": 0}

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:  # フェーズ1の2件目で失敗
                raise OSError("locked")
            return os.rename(src, dst)

        with self.assertRaises(file_ops.BatchRenameError) as ctx:
            file_ops.batch_rename(pairs, rename_func=flaky_rename)
        self.assertEqual(ctx.exception.rollback_failures, [])
        self.assertEqual(sorted(os.listdir(self.src)), ["a.txt", "b.txt", "c.txt"])
        for p in paths:
            self.assertEqual(read(p), os.path.basename(p))

    def test_batch_rename_phase2_failure_rolls_back_all(self):
        # 入れ替え (a->b, b->a) のフェーズ2で失敗しても全件元に戻ること
        a, b, c = self._make_files(["a.txt", "b.txt", "c.txt"])
        pairs = [(a, b), (b, a), (c, os.path.join(self.src, "d.txt"))]
        calls = {"n": 0}

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] == 5:  # フェーズ1=3回、フェーズ2の2件目で失敗
                raise OSError("locked")
            return os.rename(src, dst)

        with self.assertRaises(file_ops.BatchRenameError) as ctx:
            file_ops.batch_rename(pairs, rename_func=flaky_rename)
        self.assertEqual(ctx.exception.rollback_failures, [])
        self.assertEqual(sorted(os.listdir(self.src)), ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(read(a), "a.txt")
        self.assertEqual(read(b), "b.txt")
        self.assertEqual(read(c), "c.txt")

    def test_batch_rename_rollback_failure_is_reported(self):
        paths = self._make_files(["a.txt", "b.txt"])
        pairs = [(p, os.path.join(self.src, "new-" + os.path.basename(p))) for p in paths]
        calls = {"n": 0}

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] in (3, 4):  # フェーズ2の1件目と、そのロールバックで失敗
                raise OSError("locked")
            return os.rename(src, dst)

        with self.assertRaises(file_ops.BatchRenameError) as ctx:
            file_ops.batch_rename(pairs, rename_func=flaky_rename)
        failures = ctx.exception.rollback_failures
        self.assertEqual(len(failures), 1)
        current, original, _reason = failures[0]
        self.assertEqual(original, paths[0])
        self.assertTrue(os.path.exists(current))  # 一時名のまま残っている場所が分かる
        self.assertEqual(read(paths[1]), "b.txt")  # 他は元に戻っている

    def test_batch_rename_refuses_existing_target(self):
        a, b = self._make_files(["a.txt", "b.txt"])
        with self.assertRaises(file_ops.BatchRenameError):
            file_ops.batch_rename([(a, b)])  # b は退避対象でない既存ファイル
        self.assertEqual(read(a), "a.txt")
        self.assertEqual(read(b), "b.txt")


class AdsOrderTests(FileOpsTestCase):
    def test_named_streams_copied_before_copystat(self):
        # 読み取り専用ファイルでも付随データコピーが失敗しないよう、
        # copystat (属性移行) より先に付随データをコピーすること
        src = os.path.join(self.src, "a.txt")
        write(src, "body")
        order = []
        real_copystat = file_ops.shutil.copystat

        def recording_copystat(s, d):
            order.append("copystat")
            return real_copystat(s, d)

        with mock.patch.object(
            file_ops, "_copy_named_streams",
            side_effect=lambda s, d: order.append("streams"),
        ), mock.patch.object(file_ops.shutil, "copystat", recording_copystat):
            file_ops.copy_item(src, self.dst)
        self.assertEqual(order, ["streams", "copystat"])


class V194RegressionTests(FileOpsTestCase):
    """v1.9.4: 再レビュー指摘 (ワースト5 + 実害) の回帰テスト。"""

    def test_zip_entry_parts_rejects_dangerous_names(self):
        for bad in (
            "a.txt:evil:$DATA",  # NTFS 付随データ狙い
            "C:/evil.txt",        # ドライブ文字
            "CON.txt", "nul", "COM1", "lpt9.log",  # Windows 予約名
            "name.", "name ",     # 末尾ドット / 空白
            "dir/CON/x.txt",
            "../escape.txt",
        ):
            self.assertEqual(file_ops._zip_entry_parts(bad), [], bad)
        self.assertEqual(file_ops._zip_entry_parts("dir/ok.txt"), ["dir", "ok.txt"])
        self.assertEqual(file_ops._zip_entry_parts("console.txt"), ["console.txt"])

    def test_extract_skips_dangerous_entry_names(self):
        import zipfile

        archive = os.path.join(self.root, "evil.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.txt:evil", "bad")
            zf.writestr("CON.txt", "bad")
            zf.writestr("ok.txt", "good")
        created = file_ops.extract_zip(archive, self.dst)
        self.assertEqual(created, [os.path.join(self.dst, "ok.txt")])
        self.assertEqual(sorted(os.listdir(self.dst)), ["ok.txt"])

    def test_extract_created_empty_when_all_skipped(self):
        write(os.path.join(self.src, "a.txt"), "new")
        archive = file_ops.create_zip([os.path.join(self.src, "a.txt")], self.root)
        write(os.path.join(self.dst, "a.txt"), "old")
        created = file_ops.extract_zip(archive, self.dst)  # 既定はスキップ
        self.assertEqual(created, [])
        self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    def test_extract_dir_overwrite_existing_file(self):
        import zipfile

        archive = os.path.join(self.root, "d.zip")
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("d/", "")
            zf.writestr("d/x.txt", "x")
        write(os.path.join(self.dst, "d"), "file")
        created = file_ops.extract_zip(
            archive, self.dst, on_conflict=file_ops.ZIP_CONFLICT_OVERWRITE
        )
        self.assertEqual(created, [os.path.join(self.dst, "d")])
        self.assertEqual(read(os.path.join(self.dst, "d", "x.txt")), "x")

    def test_batch_rename_rejects_duplicate_old(self):
        a = os.path.join(self.src, "a.txt")
        write(a)
        with self.assertRaises(file_ops.BatchRenameError):
            file_ops.batch_rename(
                [(a, os.path.join(self.src, "b.txt")),
                 (a, os.path.join(self.src, "c.txt"))]
            )
        self.assertTrue(os.path.exists(a))

    def test_is_junction_and_link_like(self):
        plain = os.path.join(self.src, "plain")
        os.makedirs(plain)
        self.assertFalse(file_ops.is_junction(plain))
        self.assertFalse(file_ops.is_link_like(plain))
        link = os.path.join(self.src, "link")
        try:
            os.symlink(plain, link)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        self.assertTrue(file_ops.is_link_like(link))

    def test_copy_tree_does_not_follow_dir_link(self):
        write(os.path.join(self.src, "real", "x.txt"), "x")
        try:
            os.symlink(
                os.path.join(self.src, "real"), os.path.join(self.src, "link")
            )
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        dest = file_ops.copy_item(self.src, self.dst)
        self.assertTrue(os.path.islink(os.path.join(dest, "link")))
        self.assertEqual(read(os.path.join(dest, "real", "x.txt")), "x")

    def test_folder_total_size_ignores_dir_link(self):
        write(os.path.join(self.src, "real", "x.txt"), "12345")
        try:
            os.symlink(
                os.path.join(self.src, "real"), os.path.join(self.src, "link")
            )
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        self.assertEqual(file_ops.folder_total_size(self.src), 5)

    def test_merge_replaces_readonly_file(self):
        import stat as stat_module

        write(os.path.join(self.src, "d", "a.txt"), "new")
        write(os.path.join(self.dst, "d", "a.txt"), "old")
        os.chmod(
            os.path.join(self.dst, "d", "a.txt"),
            stat_module.S_IREAD,
        )
        try:
            file_ops.copy_item(
                os.path.join(self.src, "d"),
                self.dst,
                on_conflict=file_ops.CONFLICT_MERGE,
            )
            self.assertEqual(read(os.path.join(self.dst, "d", "a.txt")), "new")
        finally:
            os.chmod(
                os.path.join(self.dst, "d", "a.txt"),
                stat_module.S_IWRITE | stat_module.S_IREAD,
            )

    def test_swap_backup_delete_failure_is_reported(self):
        staged = os.path.join(self.src, "staged.txt")
        dest = os.path.join(self.dst, "a.txt")
        write(staged, "new")
        write(dest, "old")
        with mock.patch.object(
            file_ops, "_remove_any", side_effect=OSError("locked")
        ):
            with self.assertRaises(OSError) as ctx:
                file_ops._swap_into_place(staged, dest)
        # 差し替え自体は完了し、残骸の場所がメッセージに含まれる
        self.assertEqual(read(dest), "new")
        self.assertIn(".ngf-stage-", str(ctx.exception))

    def test_swap_restore_failure_reports_backup_path(self):
        staged = os.path.join(self.src, "staged.txt")
        dest = os.path.join(self.dst, "a.txt")
        write(staged, "new")
        write(dest, "old")
        real_rename = os.rename
        calls = {"n": 0}

        def flaky_rename(src_path, dst_path):
            calls["n"] += 1
            if calls["n"] == 1:
                return real_rename(src_path, dst_path)  # dest -> backup
            raise OSError("cannot rename")

        with mock.patch.object(file_ops.os, "rename", flaky_rename):
            with self.assertRaises(OSError) as ctx:
                file_ops._swap_into_place(staged, dest)
        self.assertIn(".ngf-stage-", str(ctx.exception))
        # 元のファイルは退避先に残っている
        leftovers = [
            n for n in os.listdir(self.dst) if n.startswith(".ngf-stage-")
        ]
        self.assertEqual(len(leftovers), 1)
        self.assertEqual(read(os.path.join(self.dst, leftovers[0])), "old")


class V195RegressionTests(FileOpsTestCase):
    """v1.9.5: chmod / SFTP 認証 / known_hosts / create_zip の回帰テスト。"""

    def test_make_writable_preserves_exec_bit(self):
        import stat as stat_mod

        d = os.path.join(self.src, "rodir")
        os.makedirs(d)
        os.chmod(d, 0o555)
        try:
            file_ops._make_writable(d)
            mode = stat_mod.S_IMODE(os.stat(d).st_mode)
            self.assertTrue(mode & stat_mod.S_IWUSR)
            self.assertTrue(mode & stat_mod.S_IXUSR)  # 実行権限を外さない
            self.assertTrue(mode & stat_mod.S_IRUSR)
        finally:
            os.chmod(d, 0o755)

    def test_delete_readonly_tree_linux(self):
        # 親フォルダが読み取り専用でも中身ごと消せること
        d = os.path.join(self.src, "tree")
        sub = os.path.join(d, "sub")
        os.makedirs(sub)
        write(os.path.join(sub, "ro.txt"), "x")
        os.chmod(os.path.join(sub, "ro.txt"), 0o444)
        os.chmod(sub, 0o555)
        os.chmod(d, 0o555)
        try:
            file_ops.delete_item(d, permanent=True)
        finally:
            for root, dirs, files in os.walk(self.src):
                for name in dirs + files:
                    try:
                        os.chmod(os.path.join(root, name), 0o755)
                    except OSError:
                        pass
        self.assertFalse(os.path.exists(d))

    def test_keyboard_interactive_only_password_prompts(self):
        from core.network_fs import keyboard_interactive_responses

        # 単一のパスワードプロンプト (NAS 等)
        self.assertEqual(
            keyboard_interactive_responses([("Password: ", False)], "secret"),
            ["secret"],
        )
        # パスワード + 認証コード: コード側にパスワードを渡さない
        self.assertEqual(
            keyboard_interactive_responses(
                [("Password: ", False), ("Verification code: ", True)], "secret"
            ),
            ["secret", ""],
        )
        # 認証コードだけなら返さない
        self.assertEqual(
            keyboard_interactive_responses([("One-time code: ", False)], "secret"),
            [""],
        )
        # 複数プロンプトで不明なものには返さない
        self.assertEqual(
            keyboard_interactive_responses(
                [("Username: ", True), ("Password: ", False)], "secret"
            ),
            ["", "secret"],
        )

    def test_known_hosts_ipv6_label(self):
        from core.known_hosts import host_label

        self.assertEqual(host_label("[::1]", 2222), "[::1]:2222")
        self.assertEqual(host_label("::1", 2222), "[::1]:2222")
        self.assertEqual(host_label("Example.COM", 22), "example.com")
        self.assertEqual(host_label("example.com", 2222), "[example.com]:2222")

    def test_known_hosts_broken_line_logged_and_kept_entries(self):
        from core.known_hosts import KnownHosts, STATUS_KNOWN

        path = os.path.join(self.root, "known_hosts")
        kh = KnownHosts(path)
        kh.add("example.com", 22, "ssh-ed25519", b"keyblob")
        with open(path, "a", encoding="utf-8") as f:
            f.write("broken-line\n")
            f.write("host ssh-rsa !!!not-base64!!!\n")
        with self.assertLogs("NextGenFiler", level="WARNING"):
            status = kh.status("example.com", 22, "ssh-ed25519", b"keyblob")
        self.assertEqual(status, STATUS_KNOWN)

    def test_create_zip_rejects_escaping_archive_name(self):
        write(os.path.join(self.src, "a.txt"), "a")
        for bad in ("../evil", "..\\evil", "/tmp/evil", "sub/evil", "C:evil", ".."):
            with self.assertRaises(ValueError, msg=bad):
                file_ops.create_zip(
                    [os.path.join(self.src, "a.txt")], self.dst, archive_name=bad
                )
        self.assertEqual(os.listdir(self.dst), [])

    def test_create_zip_failure_leaves_no_partial_zip(self):
        write(os.path.join(self.src, "a.txt"), "a")
        with mock.patch.object(
            file_ops.zipfile.ZipFile, "write", side_effect=OSError("disk full")
        ):
            with self.assertRaises(OSError):
                file_ops.create_zip([os.path.join(self.src, "a.txt")], self.dst)
        self.assertEqual(os.listdir(self.dst), [])  # 一時ファイルも残らない

class V196RegressionTests(FileOpsTestCase):
    """v1.9.6: マージリンク / ZIP重複・予約名 / SFTP / known_hosts 等。"""

    def test_reserved_name_bypasses(self):
        for bad in ("CON .txt", "NUL .exe", "COM1 .bat", "CONIN$", "CONOUT$",
                    "COM0", "LPT0.txt", "COM\u00b9.txt"):
            self.assertTrue(file_ops.is_reserved_windows_name(bad), bad)
            with self.assertRaises(ValueError, msg=bad):
                file_ops.validate_item_name(bad)
        self.assertFalse(file_ops.is_reserved_windows_name("console.txt"))
        self.assertEqual(file_ops._zip_entry_parts("CON .txt"), [])
        self.assertEqual(file_ops._zip_entry_parts("dir/NUL .exe"), [])

    def test_safe_local_name_reserved_bypass(self):
        from core.network_fs import safe_local_name

        self.assertTrue(safe_local_name("CON .txt").startswith("_"))
        self.assertTrue(safe_local_name("COM0").startswith("_"))

    def test_known_hosts_rejects_injection_and_replace_atomic(self):
        from core.known_hosts import KnownHosts, STATUS_CHANGED, STATUS_KNOWN

        path = os.path.join(self.root, "known_hosts")
        kh = KnownHosts(path)
        kh.add("example.com", 22, "ssh-ed25519", b"oldkey")
        for bad_host in ("evil.com\ninjected ssh-rsa AAAA", "a b.com", "", "x\ty"):
            with self.assertRaises(ValueError, msg=repr(bad_host)):
                kh.add(bad_host, 22, "ssh-ed25519", b"k")
        # replace は古い鍵を消してから保存するのではなく原子的に置き換える
        kh.replace("example.com", 22, "ssh-rsa", b"newkey")
        self.assertEqual(kh.status("example.com", 22, "ssh-rsa", b"newkey"), STATUS_KNOWN)
        self.assertEqual(
            kh.status("example.com", 22, "ssh-ed25519", b"oldkey"), STATUS_CHANGED
        )
        # 保存に失敗しても元の記録が残る (MITM ダウングレード防止)
        with mock.patch.object(KnownHosts, "_save", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                kh.replace("example.com", 22, "ssh-rsa", b"another")
        self.assertEqual(kh.status("example.com", 22, "ssh-rsa", b"newkey"), STATUS_KNOWN)

    def test_keyboard_interactive_unknown_single_prompt(self):
        from core.network_fs import keyboard_interactive_responses

        for prompt in ("Enter PIN: ", "Challenge: ", "Secret: ", "Answer: "):
            self.assertEqual(
                keyboard_interactive_responses([(prompt, False)], "secret"),
                [""],
                prompt,
            )
        # エコーありプロンプトにはパスワードを返さない
        self.assertEqual(
            keyboard_interactive_responses([("Password: ", True)], "secret"), [""]
        )
        # NAS 等の単純なパスワード要求は従来通り
        self.assertEqual(
            keyboard_interactive_responses([("Password: ", False)], "secret"),
            ["secret"],
        )

    def test_zip_duplicate_entry_last_wins_everywhere(self):
        archive = os.path.join(self.src, "dup.zip")
        with file_ops.zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.txt", "first")
            zf.writestr("a.txt", "second-content")
        entries = file_ops.list_zip_entries(archive)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].size, len("second-content"))
        assessment = file_ops.evaluate_zip_entry(archive, "a.txt")
        self.assertEqual(assessment.total_size, len("second-content"))
        out = file_ops.extract_zip_entry(archive, "a.txt", self.dst)
        with open(out, encoding="utf-8") as f:
            self.assertEqual(f.read(), "second-content")
        dest2 = os.path.join(self.root, "dst2")
        os.makedirs(dest2)
        file_ops.extract_zip(archive, dest2)
        with open(os.path.join(dest2, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "second-content")

    def test_zip_case_collision_last_wins(self):
        # v1.9.7: 大文字小文字だけ違う重複も最後のエントリ優先で統一。
        # ZIP 内同士の重なりは衝突として報告せず、最後の1つだけ展開する
        archive = os.path.join(self.src, "case.zip")
        with file_ops.zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.txt", "lower")
            zf.writestr("A.TXT", "upper")
        conflicts = file_ops.find_zip_extract_conflicts(archive, self.dst)
        self.assertEqual(conflicts, [])
        file_ops.extract_zip(archive, self.dst)
        self.assertEqual(os.listdir(self.dst), ["A.TXT"])
        with open(os.path.join(self.dst, "A.TXT"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "upper")

    def test_extract_implicit_dir_over_existing_file(self):
        # 明示的な d/ 項目が無く、展開先に同名ファイル d がある場合
        archive = os.path.join(self.src, "implicit.zip")
        with file_ops.zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("d/file.txt", "hello")
        write(os.path.join(self.dst, "d"), "blocking file")
        # スキップ指定では既存ファイルを壊さず、展開もしない
        result = file_ops.extract_zip(archive, self.dst)
        self.assertEqual(result, [])
        with open(os.path.join(self.dst, "d"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "blocking file")
        # 上書き確認済みならフォルダに差し替えて展開できる
        file_ops.extract_zip(
            archive, self.dst, on_conflict=file_ops.ZIP_CONFLICT_OVERWRITE
        )
        with open(os.path.join(self.dst, "d", "file.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello")

    def test_extract_applies_zone_identifier(self):
        archive = os.path.join(self.src, "motw.zip")
        with file_ops.zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.txt", "data")
        applied = []
        with mock.patch.object(
            file_ops, "_read_zone_identifier", return_value=b"[ZoneTransfer]"
        ), mock.patch.object(
            file_ops, "_apply_zone_identifier",
            side_effect=lambda p, d: applied.append((p, d)),
        ):
            file_ops.extract_zip(archive, self.dst)
        self.assertEqual(len(applied), 1)
        self.assertTrue(applied[0][0].endswith("a.txt"))
        self.assertEqual(applied[0][1], b"[ZoneTransfer]")

    def test_is_inside_through_symlink(self):
        real = os.path.join(self.src, "real")
        os.makedirs(os.path.join(real, "sub"))
        link = os.path.join(self.src, "link")
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        # リンク経由で自分自身の中へはコピーできない
        self.assertTrue(file_ops._is_inside(os.path.join(link, "sub"), real))
        with self.assertRaises(ValueError):
            file_ops.copy_item(real, os.path.join(link, "sub"))

    def test_merge_link_failure_restores_existing(self):
        # マージでリンクを差し替えるとき、作成に失敗しても宛先が残る
        src_dir = os.path.join(self.src, "tree")
        dst_dir = os.path.join(self.dst, "tree")
        os.makedirs(src_dir)
        os.makedirs(dst_dir)
        write(os.path.join(self.src, "target.txt"), "target")
        try:
            os.symlink(
                os.path.join(self.src, "target.txt"),
                os.path.join(src_dir, "item.txt"),
            )
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        write(os.path.join(dst_dir, "item.txt"), "existing data")
        with mock.patch.object(
            file_ops, "_copy_link", side_effect=OSError("WinError 1314")
        ):
            with self.assertRaises(OSError):
                file_ops.copy_item(
                    src_dir, self.dst, on_conflict=file_ops.CONFLICT_MERGE
                )
        with open(os.path.join(dst_dir, "item.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "existing data")

    def test_folder_ads_copied_in_tree(self):
        src_dir = os.path.join(self.src, "tree")
        os.makedirs(os.path.join(src_dir, "sub"))
        write(os.path.join(src_dir, "sub", "a.txt"), "a")
        calls = []
        with mock.patch.object(
            file_ops, "_copy_named_streams",
            side_effect=lambda s, d: calls.append(s),
        ):
            file_ops.copy_item(src_dir, self.dst)
        # ルートとサブフォルダ自体の ADS コピーが呼ばれる
        self.assertIn(src_dir, calls)
        self.assertIn(os.path.join(src_dir, "sub"), calls)

    def test_create_zip_duplicate_and_reserved_name(self):
        d1 = os.path.join(self.src, "one")
        d2 = os.path.join(self.src, "two")
        os.makedirs(d1)
        os.makedirs(d2)
        write(os.path.join(d1, "same.txt"), "1")
        write(os.path.join(d2, "same.txt"), "2")
        with self.assertRaises(ValueError):
            file_ops.create_zip(
                [os.path.join(d1, "same.txt"), os.path.join(d2, "same.txt")],
                self.dst,
            )
        for bad in ("CON", "CON .zip", "a*b", "name|pipe"):
            with self.assertRaises(ValueError, msg=bad):
                file_ops.create_zip(
                    [os.path.join(d1, "same.txt")], self.dst, archive_name=bad
                )

    def test_make_writable_does_not_chmod_link_target(self):
        target = os.path.join(self.src, "target.txt")
        write(target, "x")
        os.chmod(target, 0o444)
        link = os.path.join(self.src, "link.txt")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            os.chmod(target, 0o644)
            self.skipTest("シンボリックリンクを作れない環境")
        try:
            self.assertIsNone(file_ops._make_writable(link))
            import stat as stat_mod

            self.assertFalse(os.stat(target).st_mode & stat_mod.S_IWUSR)
        finally:
            os.chmod(target, 0o644)



class V197CoreTests(FileOpsTestCase):
    """v1.9.7 core: ZIP重複統一 / MOTW / リンク自己マージ / 権限復元 /
    create_zip / known_hosts破損 / 認証プロンプト / サイズ計算 /
    キャンセルAPI / SFTP競合。"""

    def _make_zip(self, name, entries):
        archive = os.path.join(self.src, name)
        with file_ops.zipfile.ZipFile(archive, "w") as zf:
            for arcname, data in entries:
                zf.writestr(arcname, data)
        return archive

    # --- 1. ZIP 大文字小文字重複の統一 ---
    def test_zip_case_duplicate_last_wins_everywhere(self):
        archive = self._make_zip(
            "case-dup.zip", [("a.txt", "lower"), ("A.TXT", "UPPER-content")]
        )
        entries = file_ops.list_zip_entries(archive)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, "A.TXT")
        self.assertEqual(entries[0].size, len("UPPER-content"))
        assessment = file_ops.evaluate_zip_entry(archive, "a.txt")
        self.assertEqual(assessment.total_size, len("UPPER-content"))
        self.assertEqual(assessment.display_name, "A.TXT")
        single = os.path.join(self.root, "single")
        os.makedirs(single)
        out = file_ops.extract_zip_entry(archive, "a.txt", single)
        self.assertEqual(os.path.basename(out), "A.TXT")
        self.assertEqual(read(out), "UPPER-content")
        file_ops.extract_zip(archive, self.dst)
        self.assertEqual(os.listdir(self.dst), ["A.TXT"])
        self.assertEqual(read(os.path.join(self.dst, "A.TXT")), "UPPER-content")

    def test_zip_file_vs_folder_collision_last_wins(self):
        # ファイル a の後にフォルダ a/ : フォルダが勝つ
        archive = self._make_zip("file-dir.zip", [("a", "file"), ("a/", "")])
        entries = file_ops.list_zip_entries(archive)
        self.assertEqual([(e.name, e.is_dir) for e in entries], [("a", True)])
        with self.assertRaises(FileNotFoundError):
            file_ops.extract_zip_entry(archive, "a", self.dst)
        file_ops.extract_zip(archive, self.dst)
        self.assertTrue(os.path.isdir(os.path.join(self.dst, "a")))
        # フォルダ a/ の後にファイル a : ファイルが勝つ
        archive2 = self._make_zip("dir-file.zip", [("a/", ""), ("a", "file-body")])
        entries2 = file_ops.list_zip_entries(archive2)
        self.assertEqual([(e.name, e.is_dir) for e in entries2], [("a", False)])
        dst2 = os.path.join(self.root, "dst2")
        os.makedirs(dst2)
        file_ops.extract_zip(archive2, dst2)
        self.assertEqual(read(os.path.join(dst2, "a")), "file-body")
        single = os.path.join(self.root, "single2")
        os.makedirs(single)
        out = file_ops.extract_zip_entry(archive2, "a", single)
        self.assertEqual(read(out), "file-body")

    def test_zip_file_vs_child_collision_last_wins(self):
        # a (ファイル) の後に a/b.txt : フォルダ a として b.txt が勝つ
        archive = self._make_zip(
            "file-child.zip", [("a", "file"), ("a/b.txt", "child")]
        )
        entries = file_ops.list_zip_entries(archive)
        self.assertEqual([(e.name, e.is_dir) for e in entries], [("a", True)])
        file_ops.extract_zip(archive, self.dst)
        self.assertEqual(read(os.path.join(self.dst, "a", "b.txt")), "child")
        # a/b.txt の後に A (ファイル) : ファイルだけが残る
        archive2 = self._make_zip(
            "child-file.zip", [("a/b.txt", "child"), ("A", "file-body")]
        )
        entries2 = file_ops.list_zip_entries(archive2)
        self.assertEqual([(e.name, e.is_dir) for e in entries2], [("A", False)])
        dst2 = os.path.join(self.root, "dst2")
        os.makedirs(dst2)
        file_ops.extract_zip(archive2, dst2)
        self.assertEqual(os.listdir(dst2), ["A"])
        self.assertEqual(read(os.path.join(dst2, "A")), "file-body")

    # --- 2. MOTW は差し替え前に付与し、失敗は例外 ---
    def test_motw_applied_to_staging_before_swap(self):
        archive = self._make_zip("motw.zip", [("a.txt", "data")])
        seen = []

        def fake_apply(path, data):
            seen.append((path, os.path.exists(path),
                         os.path.exists(os.path.join(self.dst, "a.txt"))))
            return True

        with mock.patch.object(
            file_ops, "_read_zone_identifier", return_value=b"[ZoneTransfer]"
        ), mock.patch.object(
            file_ops, "_apply_zone_identifier", side_effect=fake_apply
        ):
            file_ops.extract_zip(archive, self.dst)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][1])   # ステージング内ファイルが存在する
        self.assertFalse(seen[0][2])  # まだ本来の場所へ移されていない
        self.assertNotEqual(seen[0][0], os.path.join(self.dst, "a.txt"))

    def test_motw_failure_aborts_extract_and_entry(self):
        archive = self._make_zip("motw-fail.zip", [("a.txt", "data")])
        with mock.patch.object(
            file_ops, "_read_zone_identifier", return_value=b"[ZoneTransfer]"
        ), mock.patch.object(
            file_ops, "_apply_zone_identifier", return_value=False
        ):
            with self.assertRaises(OSError):
                file_ops.extract_zip(archive, self.dst)
            self.assertEqual(os.listdir(self.dst), [])  # 残骸も残らない
            write(os.path.join(self.dst, "a.txt"), "old")
            with self.assertRaises(OSError):
                file_ops.extract_zip_entry(archive, "a.txt", self.dst)
            self.assertEqual(read(os.path.join(self.dst, "a.txt")), "old")

    # --- 3. リンク経由の自己マージ防止 ---
    def test_resolve_dest_through_symlink_no_self_merge(self):
        real_parent = os.path.join(self.root, "real")
        os.makedirs(os.path.join(real_parent, "d"))
        write(os.path.join(real_parent, "d", "a.txt"), "body")
        link_parent = os.path.join(self.root, "link-parent")
        try:
            os.symlink(real_parent, link_parent)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        dest, merging = file_ops._resolve_dest(
            os.path.join(real_parent, "d"), link_parent, file_ops.CONFLICT_MERGE
        )
        self.assertFalse(merging)
        self.assertNotEqual(
            os.path.realpath(dest), os.path.realpath(os.path.join(real_parent, "d"))
        )
        result = file_ops.copy_item(
            os.path.join(real_parent, "d"), link_parent,
            on_conflict=file_ops.CONFLICT_MERGE,
        )
        self.assertEqual(read(os.path.join(result, "a.txt")), "body")
        self.assertEqual(
            read(os.path.join(real_parent, "d", "a.txt")), "body"
        )

    # --- 4. rmtree で変更した親フォルダ権限の復元 ---
    def test_rmtree_restores_parent_mode(self):
        import stat as stat_mod

        parent = os.path.join(self.root, "parent")
        tree = os.path.join(parent, "tree")
        os.makedirs(tree)
        os.chmod(parent, 0o555)
        try:
            def fake_rmtree(path, onexc=None, onerror=None):
                handler = onexc or onerror
                handler(os.rmdir, path, None)

            with mock.patch.object(file_ops.shutil, "rmtree", fake_rmtree):
                file_ops._rmtree(tree)
            self.assertFalse(os.path.exists(tree))
            self.assertEqual(
                stat_mod.S_IMODE(os.stat(parent).st_mode), 0o555
            )
            # 削除に失敗した場合も親の権限は戻る
            os.makedirs(tree)

            def failing_rmtree(path, onexc=None, onerror=None):
                handler = onexc or onerror

                def boom(_path):
                    raise OSError("locked")

                handler(boom, path, None)

            with mock.patch.object(file_ops.shutil, "rmtree", failing_rmtree):
                with self.assertRaises(OSError):
                    file_ops._rmtree(tree)
            self.assertEqual(
                stat_mod.S_IMODE(os.stat(parent).st_mode), 0o555
            )
        finally:
            os.chmod(parent, 0o755)

    # --- 5. create_zip: 直指定リンク拒否 / 1980年以前の日時 ---
    def test_create_zip_rejects_direct_symlink(self):
        write(os.path.join(self.src, "a.txt"), "a")
        os.makedirs(os.path.join(self.src, "d"))
        link_file = os.path.join(self.src, "link.txt")
        link_dir = os.path.join(self.src, "link-dir")
        try:
            os.symlink(os.path.join(self.src, "a.txt"), link_file)
            os.symlink(os.path.join(self.src, "d"), link_dir)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        for link in (link_file, link_dir):
            with self.assertRaises(ValueError, msg=link):
                file_ops.create_zip([link], self.dst)
        self.assertEqual(os.listdir(self.dst), [])

    def test_create_zip_pre_1980_mtime(self):
        p = os.path.join(self.src, "old.txt")
        write(p, "old-body")
        try:
            os.utime(p, (0, 0))  # 1970-01-01
        except OSError:
            self.skipTest("古い日時を設定できない環境")
        archive = file_ops.create_zip([p], self.dst)
        with file_ops.zipfile.ZipFile(archive) as zf:
            info = zf.infolist()[0]
            self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
            self.assertEqual(zf.read(info.filename), b"old-body")

    # --- 6. known_hosts 破損 (UTF-8 で読めない) ---
    def test_known_hosts_undecodable_backed_up_and_empty(self):
        from core.known_hosts import KnownHosts, STATUS_UNKNOWN

        path = os.path.join(self.root, "known_hosts")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe broken \x80\x81")
        kh = KnownHosts(path)
        with self.assertLogs("NextGenFiler", level="WARNING"):
            status = kh.status("example.com", 22, "ssh-ed25519", b"key")
        self.assertEqual(status, STATUS_UNKNOWN)
        self.assertFalse(os.path.exists(path))
        backup = path + ".corrupt"
        self.assertTrue(os.path.exists(backup))
        with open(backup, "rb") as f:
            self.assertEqual(f.read(), b"\xff\xfe broken \x80\x81")
        # 退避後は通常通り保存できる
        kh.add("example.com", 22, "ssh-ed25519", b"key")
        self.assertEqual(
            kh.status("example.com", 22, "ssh-ed25519", b"key"), "known"
        )

    # --- 7. パスワード変更プロンプト ---
    def test_keyboard_interactive_password_change_prompts(self):
        from core.network_fs import keyboard_interactive_responses

        for prompt in (
            "New password: ", "Old password: ", "Current password: ",
            "Enter new password: ", "Retype new password: ",
            "Confirm password: ", "Your password expired. New password: ",
            "新しいパスワード: ", "現在のパスワード: ",
        ):
            self.assertEqual(
                keyboard_interactive_responses([(prompt, False)], "secret"),
                [""],
                prompt,
            )
        # 変更手続き一式でも現行パスワードをどこにも返さない
        self.assertEqual(
            keyboard_interactive_responses(
                [("Old password: ", False), ("New password: ", False),
                 ("Retype new password: ", False)],
                "secret",
            ),
            ["", "", ""],
        )
        # 通常のパスワード要求は従来通り
        self.assertEqual(
            keyboard_interactive_responses([("Password: ", False)], "secret"),
            ["secret"],
        )

    # --- 8. FolderSizeWorker / retain_worker ---
    def test_folder_size_worker_walk_error_is_failure(self):
        try:
            from core.size_worker import FolderSizeWorker
        except ImportError:
            self.skipTest("PySide6 が無い環境")
        worker = FolderSizeWorker(os.path.join(self.root, "missing"))
        failed = []
        calculated = []
        worker.size_failed.connect(lambda p, r: failed.append((p, r)))
        worker.size_calculated.connect(lambda p, s: calculated.append((p, s)))
        worker.run()
        self.assertEqual(len(failed), 1)
        self.assertEqual(calculated, [])

    def test_retain_worker_queued_connection(self):
        try:
            from PySide6.QtCore import Qt

            from core import size_worker
        except ImportError:
            self.skipTest("PySide6 が無い環境")
        worker = mock.Mock()
        worker.isFinished.return_value = False
        try:
            size_worker.retain_worker(worker)
            worker.finished.connect.assert_called_once()
            args = worker.finished.connect.call_args[0]
            self.assertEqual(args[1], Qt.QueuedConnection)
            with size_worker._LIVE_WORKERS_LOCK:
                self.assertIn(worker, size_worker._LIVE_WORKERS)
        finally:
            with size_worker._LIVE_WORKERS_LOCK:
                size_worker._LIVE_WORKERS.discard(worker)

    # --- 9. キャンセルAPI / リンクskip ---
    def test_cancel_callbacks(self):
        archive = self._make_zip("cancel.zip", [("a.txt", "a")])
        cancelled = lambda: True  # noqa: E731
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.evaluate_zip_archive(archive, self.dst, is_cancelled=cancelled)
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.find_zip_extract_conflicts(
                archive, self.dst, is_cancelled=cancelled
            )
        with self.assertRaises(file_ops.OperationCancelled):
            file_ops.find_items_with_named_streams(
                [self.src], is_cancelled=cancelled
            )
        # キャンセルしなければ従来通り
        self.assertEqual(
            file_ops.find_zip_extract_conflicts(
                archive, self.dst, is_cancelled=lambda: False
            ),
            [],
        )

    def test_find_items_with_named_streams_skips_links(self):
        write(os.path.join(self.src, "real.txt"), "x")
        write(os.path.join(self.src, "target-dir", "inner.txt"), "y")
        link_file = os.path.join(self.src, "link.txt")
        link_dir = os.path.join(self.src, "link-dir")
        try:
            os.symlink(os.path.join(self.src, "real.txt"), link_file)
            os.symlink(os.path.join(self.src, "target-dir"), link_dir)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        seen = []

        def fake_list(path):
            seen.append(path)
            return []

        with mock.patch.object(file_ops.os, "name", "nt"), mock.patch.object(
            file_ops, "list_named_streams", side_effect=fake_list
        ):
            result = file_ops.find_items_with_named_streams([self.src, link_file])
        self.assertEqual(result, [])
        self.assertNotIn(link_file, seen)
        self.assertNotIn(link_dir, seen)
        self.assertFalse(any(p.startswith(link_dir) for p in seen))
        self.assertIn(os.path.join(self.src, "real.txt"), seen)

    # --- 10. SFTP disconnect と connect / list_dir の競合 ---
    def test_sftp_disconnect_during_connect(self):
        import threading

        from core.known_hosts import STATUS_KNOWN
        from core.network_fs import SFTPManager, TransferCancelled

        mgr = SFTPManager(os.path.join(self.root, "known_hosts"))
        started = threading.Event()
        release = threading.Event()
        fake_transport = mock.Mock()
        fake_key = mock.Mock()
        fake_key.get_name.return_value = "ssh-ed25519"
        fake_key.asbytes.return_value = b"key"

        def fake_open(hostname, port, timeout, on_transport=None):
            if on_transport is not None:
                on_transport(fake_transport)
            started.set()
            release.wait(5)
            return fake_transport, fake_key

        errors = []

        def run_connect():
            try:
                mgr.connect("example.com", 22, "user", "secret")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(mgr, "_open_transport", side_effect=fake_open), \
                mock.patch.object(mgr, "host_key_status", return_value=STATUS_KNOWN), \
                mock.patch.object(mgr, "_authenticate", lambda *a: None):
            thread = threading.Thread(target=run_connect)
            thread.start()
            self.assertTrue(started.wait(5))
            mgr.disconnect()
            # 接続中の transport が閉じられて中断される
            fake_transport.close.assert_called()
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], TransferCancelled)
        self.assertFalse(mgr.connected)
        self.assertIsNone(mgr.sftp)
        self.assertIsNone(mgr.transport)

    def test_sftp_disconnect_during_list_dir(self):
        import threading

        from core.network_fs import SFTPManager, TransferCancelled

        mgr = SFTPManager(os.path.join(self.root, "known_hosts"))
        started = threading.Event()
        release = threading.Event()
        fake_sftp = mock.Mock()

        def fake_listdir(path):
            started.set()
            release.wait(5)
            return []

        fake_sftp.listdir_attr.side_effect = fake_listdir
        mgr.sftp = fake_sftp
        mgr.transport = mock.Mock()
        mgr.connected = True
        mgr.home_path = mgr.current_path = "/home/user"

        errors = []

        def run_list():
            try:
                mgr.list_dir("/other")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=run_list)
        thread.start()
        self.assertTrue(started.wait(5))
        mgr.disconnect()
        fake_sftp.close.assert_called()
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], TransferCancelled)
        self.assertEqual(mgr.current_path, "/")
        self.assertFalse(mgr.connected)


if __name__ == "__main__":
    unittest.main()

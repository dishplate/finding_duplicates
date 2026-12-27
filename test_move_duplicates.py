import csv
import errno
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import file_hasher
import move_duplicates


class MoveDuplicatesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "photos"
        self.root.mkdir()
        self.dest = self.base / "dupes"
        self.report = self.base / "report.csv"
        original_cwd = os.getcwd()
        os.chdir(str(self.base))
        self.addCleanup(os.chdir, original_cwd)

    def add(self, name, content=b"same"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def scan(self):
        rows = file_hasher.collect(str(self.root), str(self.report), False)
        file_hasher.write_csv(rows, str(self.report))

    def run_script(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = move_duplicates.main([str(arg) for arg in args])
        return status, out.getvalue(), err.getvalue()

    def move(self):
        return self.run_script(self.report, self.dest, "--execute")

    def mirrored(self, path):
        return self.dest / str(path).lstrip(os.sep)

    def log_path(self):
        logs = list(self.base.glob("move_log_*.csv"))
        self.assertEqual(len(logs), 1)
        return logs[0]

    def test_preview_move_and_undo(self):
        keep = self.add("SORT THESE/a, \"b\".jpg")
        extra = self.add("zzz/2024/a.jpg")
        unique = self.add("zzz/unique.jpg", b"unique")
        self.scan()

        status, out, _ = self.run_script(self.report, self.dest)
        self.assertEqual(status, 0)
        self.assertIn("Would move 1 file(s)", out)
        self.assertTrue(extra.exists())
        self.assertFalse(self.dest.exists())
        self.assertEqual(list(self.base.glob("move_log_*")), [])

        self.assertEqual(self.move()[0], 0)
        self.assertTrue(keep.exists())
        self.assertTrue(unique.exists())
        self.assertFalse(extra.exists())
        self.assertEqual(self.mirrored(extra).read_bytes(), b"same")

        log = self.log_path()
        self.assertEqual(self.run_script("--undo", log)[0], 0)
        self.assertFalse(extra.exists())
        self.assertEqual(self.run_script("--undo", log, "--execute")[0], 0)
        self.assertEqual(extra.read_bytes(), b"same")
        self.assertFalse(self.mirrored(extra).exists())

    def test_recycle_and_eadir_copies_are_not_preferred(self):
        recycled = self.add("#recycle/a.jpg")
        metadata = self.add("@eaDir/a.jpg")
        normal = self.add("stuff/a.jpg")
        self.scan()
        self.assertEqual(self.move()[0], 0)
        self.assertTrue(normal.exists())
        self.assertFalse(recycled.exists())
        self.assertFalse(metadata.exists())

    def test_next_copy_is_kept_when_first_changed(self):
        first = self.add("a.jpg")
        second = self.add("b.jpg")
        third = self.add("c.jpg")
        self.scan()
        first.write_bytes(b"edit")  # same size, different contents
        status, _, err = self.move()
        self.assertEqual(status, 0)
        self.assertIn("contents changed", err)
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(third.exists())

    def test_nothing_moves_without_a_verified_second_copy(self):
        first = self.add("a.jpg")
        second = self.add("b.jpg")
        self.scan()
        first.unlink()
        self.assertEqual(self.move()[0], 0)
        self.assertTrue(second.exists())
        self.assertFalse(self.dest.exists())

    def test_symlinks_and_hard_links_are_left_alone(self):
        keep = self.add("a.jpg")
        hard = self.root / "b.jpg"
        os.link(str(keep), str(hard))
        replaced = self.add("c.jpg")
        self.scan()
        replaced.unlink()
        replaced.symlink_to(keep)
        status, _, err = self.move()
        self.assertEqual(status, 0)
        self.assertIn("hard link", err)
        self.assertIn("symlink", err)
        self.assertTrue(hard.exists())
        self.assertTrue(replaced.is_symlink())

    def test_existing_files_are_never_overwritten(self):
        self.add("a.jpg")
        extra = self.add("b.jpg")
        self.scan()
        target = self.mirrored(extra)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"precious")
        self.assertEqual(self.move()[0], 0)
        self.assertEqual(target.read_bytes(), b"precious")
        self.assertTrue(extra.exists())

    def test_undo_does_not_overwrite_a_new_original(self):
        self.add("a.jpg")
        extra = self.add("b.jpg")
        self.scan()
        self.move()
        extra.write_bytes(b"new file")
        status, _, err = self.run_script("--undo", self.log_path(), "--execute")
        self.assertEqual(status, 1)
        self.assertIn("already exists", err)
        self.assertEqual(extra.read_bytes(), b"new file")
        self.assertEqual(self.mirrored(extra).read_bytes(), b"same")

    def test_cross_filesystem_move(self):
        self.add("a.jpg")
        extra = self.add("b.jpg")
        self.scan()
        rename = os.rename

        def cross_device(source, destination):
            if source == str(extra):
                raise OSError(errno.EXDEV, "cross-device link")
            rename(source, destination)

        with patch.object(move_duplicates.os, "rename", side_effect=cross_device):
            self.assertEqual(self.move()[0], 0)
        self.assertFalse(extra.exists())
        self.assertEqual(self.mirrored(extra).read_bytes(), b"same")
        self.assertEqual(list(self.dest.rglob(".moving-*")), [])

    def test_failed_cross_filesystem_copy_keeps_source(self):
        self.add("a.jpg")
        extra = self.add("b.jpg")
        self.scan()
        with patch.object(move_duplicates.os, "rename",
                          side_effect=OSError(errno.EXDEV, "cross-device link")), \
             patch.object(move_duplicates.shutil, "copy2",
                          side_effect=OSError(errno.ENOSPC, "disk full")):
            status, _, err = self.move()
        self.assertEqual(status, 1)
        self.assertIn("disk full", err)
        self.assertEqual(extra.read_bytes(), b"same")
        self.assertEqual([p for p in self.dest.rglob("*") if p.is_file()], [])

    @unittest.skipUnless(os.name == "posix", "requires POSIX filename bytes")
    def test_non_utf8_filename_moves_and_restores(self):
        self.add("a.jpg")
        extra = os.fsencode(str(self.root)) + b"/b-\xff.jpg"
        with open(extra, "wb") as handle:
            handle.write(b"same")
        self.scan()
        self.assertEqual(self.move()[0], 0)
        self.assertFalse(os.path.exists(extra))
        self.assertEqual(
            self.run_script("--undo", self.log_path(), "--execute")[0], 0)
        self.assertTrue(os.path.exists(extra))

    def test_wrong_csv_is_rejected(self):
        self.report.write_text("a,b\n1,2\n", encoding="utf-8")
        status, _, err = self.run_script(self.report, self.dest, "--execute")
        self.assertEqual(status, 1)
        self.assertIn("missing column", err)
        self.assertEqual(list(self.base.glob("move_log_*")), [])


if __name__ == "__main__":
    unittest.main()

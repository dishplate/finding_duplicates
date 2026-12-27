import csv
import errno
import hashlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import file_hasher


class CsvGroupingTests(unittest.TestCase):
    def test_duplicates_first_then_unique_and_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, content in (
                ("a.txt", b"alpha"),
                ("b.txt", b"beta"),
                ("c.txt", b"alpha"),
                ("d.txt", b"beta"),
                ("unique.txt", b"unique"),
                ("error1.txt", b""),
                ("error2.txt", b""),
            ):
                (root / name).write_bytes(content)

            original_hash = file_hasher.sha256_file

            def hash_with_errors(path):
                if Path(path).name.startswith("error"):
                    return None, None, "read error"
                return original_hash(path)

            output = root / "output.csv"
            with patch.object(file_hasher, "sha256_file", side_effect=hash_with_errors):
                self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 1)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))

            self.assertEqual(len(rows), 7)
            self.assertEqual(rows[0]["sha256"], rows[1]["sha256"])
            self.assertEqual(rows[2]["sha256"], rows[3]["sha256"])
            self.assertNotEqual(rows[0]["sha256"], rows[2]["sha256"])
            self.assertEqual(
                {row["sha256"] for row in rows[:4]},
                {hashlib.sha256(b"alpha").hexdigest(), hashlib.sha256(b"beta").hexdigest()},
            )
            self.assertEqual([row["duplicate"] for row in rows[:4]], ["duplicate"] * 4)
            self.assertEqual(rows[4]["file_name"], "unique.txt")
            self.assertEqual([row["duplicate"] for row in rows[4:]], [""] * 3)
            self.assertEqual([row["error"] for row in rows[5:]], ["read error"] * 2)

    def test_empty_inventory_writes_header(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output.csv"
            file_hasher.write_csv([], str(output))
            with output.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(list(csv.reader(stream)), [list(file_hasher.HEADERS)])


class ScanReliabilityTests(unittest.TestCase):
    def test_hash_error_without_message_is_recorded(self):
        with patch("builtins.open", side_effect=OSError()):
            digest, size, error = file_hasher.sha256_file("file")
        self.assertIsNone(digest)
        self.assertIsNone(size)
        self.assertEqual(error, "OSError")

    def test_folder_and_entry_errors_are_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "unreadable").mkdir()
            (root / "uninspectable").write_bytes(b"data")
            (root / "readable").write_bytes(b"data")
            output = root / "output.csv"
            original_scandir = os.scandir
            original_lstat = os.lstat

            def failing_scandir(path):
                if os.fspath(path) == str(root / "unreadable"):
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return original_scandir(path)

            def failing_lstat(path, *args, **kwargs):
                if os.fspath(path) == str(root / "uninspectable"):
                    raise PermissionError(errno.EACCES, "Permission denied", path)
                return original_lstat(path, *args, **kwargs)

            stderr = io.StringIO()
            with patch.object(file_hasher.os, "scandir", side_effect=failing_scandir), \
                 patch.object(file_hasher.os, "lstat", side_effect=failing_lstat), \
                 redirect_stderr(stderr):
                status = file_hasher.main([str(root), "-o", str(output)])

            self.assertEqual(status, 1)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual({row["file_name"] for row in rows},
                             {"unreadable", "uninspectable", "readable"})
            errors = {row["file_name"]: row for row in rows if row["error"]}
            self.assertEqual(set(errors), {"unreadable", "uninspectable"})
            self.assertTrue(all(not row["sha256"] and not row["duplicate"]
                                for row in errors.values()))
            self.assertIn(str(root / "unreadable"), stderr.getvalue())
            self.assertIn(str(root / "uninspectable"), stderr.getvalue())
            self.assertIn("incomplete scan", stderr.getvalue())

    @unittest.skipUnless(
        os.name == "posix" and getattr(os, "geteuid", lambda: 0)() != 0,
        "requires an unprivileged POSIX process",
    )
    def test_unreadable_directory_in_command_line(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inaccessible = root / "inaccessible"
            inaccessible.mkdir()
            (inaccessible / "hidden").write_bytes(b"hidden")
            (root / "visible").write_bytes(b"visible")
            output = root / "output.csv"
            inaccessible.chmod(0)
            try:
                result = subprocess.run(
                    [sys.executable, "-B", "-I", "-S", file_hasher.__file__,
                     str(root), "-o", str(output)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                inaccessible.chmod(0o700)
            self.assertEqual(result.returncode, 1)
            self.assertIn(str(inaccessible), result.stderr)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual({row["file_name"] for row in rows},
                             {"inaccessible", "visible"})
            self.assertTrue(next(row["error"] for row in rows
                                 if row["file_name"] == "inaccessible"))

    def test_inaccessible_root_is_reported_in_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing"
            output = Path(temp) / "output.csv"
            with redirect_stderr(io.StringIO()):
                self.assertEqual(file_hasher.main([str(missing), "-o", str(output)]), 1)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["file_path"], str(missing))
            self.assertTrue(rows[0]["error"])

    @unittest.skipUnless(os.name == "posix", "requires POSIX filename bytes")
    def test_non_utf8_and_formula_names_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            byte_path = os.fsencode(temp) + b"/bad-\xff"
            fd = os.open(byte_path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
            (root / "=1+1").write_bytes(b"formula")
            output = root / "output.csv"
            self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 0)
            with output.open(encoding="utf-8", errors="surrogateescape", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertIn(byte_path, {os.fsencode(row["file_path"]) for row in rows})
            self.assertIn("=1+1", {row["file_name"] for row in rows})

    @unittest.skipUnless(hasattr(os, "symlink"), "requires symlinks")
    def test_symlinks_and_broken_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            root.mkdir()
            outside = Path(temp) / "outside"
            outside.mkdir()
            (outside / "data").write_bytes(b"outside")
            (root / "file-link").symlink_to(outside / "data")
            (root / "dir-link").symlink_to(outside, target_is_directory=True)
            (root / "broken").symlink_to(outside / "missing")
            output = root / "output.csv"

            with redirect_stderr(io.StringIO()):
                self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 0)
            with output.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(list(csv.DictReader(stream)), [])

            with redirect_stderr(io.StringIO()):
                status = file_hasher.main(
                    [str(root), "-o", str(output), "--follow-symlinks"]
                )
            self.assertEqual(status, 1)
            with output.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual({row["file_name"] for row in rows}, {"file-link", "broken"})
            self.assertTrue(next(row["error"] for row in rows if row["file_name"] == "broken"))
            self.assertEqual(
                next(row["sha256"] for row in rows if row["file_name"] == "file-link"),
                hashlib.sha256(b"outside").hexdigest(),
            )

    def test_output_is_checked_before_scanning_without_truncating(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "output.csv"
            output.write_text("original", encoding="utf-8")
            file_hasher.check_output(str(output))
            self.assertEqual(output.read_text(encoding="utf-8"), "original")

            with patch.object(file_hasher, "check_output",
                              side_effect=PermissionError("output denied")), \
                 patch.object(file_hasher, "collect") as collect, \
                 redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 1)
            collect.assert_not_called()
            self.assertIn("output denied", stderr.getvalue())
            self.assertEqual(output.read_text(encoding="utf-8"), "original")

    def test_existing_output_symlink_target_is_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "scan"
            root.mkdir()
            (root / "input").write_bytes(b"content")
            target = Path(temp) / "target.csv"
            target.write_text("original", encoding="utf-8")
            output = Path(temp) / "output.csv"
            output.symlink_to(target)
            self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 0)
            self.assertTrue(output.is_symlink())
            with target.open(encoding="utf-8", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["file_name"], "input")

    def test_output_write_failure_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output.csv"
            with patch.object(file_hasher, "write_csv",
                              side_effect=OSError("output failed")), \
                 redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(file_hasher.main([temp, "-o", str(output)]), 1)
            self.assertIn("output failed", stderr.getvalue())

    def test_default_reports_use_unique_timestamped_names(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "scan"
            root.mkdir()
            (root / "input").write_bytes(b"content")
            target = Path(temp) / "existing"
            target.write_text("do not overwrite", encoding="utf-8")
            timestamp = "20261227_020000_123456"
            collision = root / ("file_hashes_" + timestamp + ".csv")
            collision.symlink_to(target)
            first = root / ("file_hashes_" + timestamp + "_1.csv")
            second = root / ("file_hashes_" + timestamp + "_2.csv")
            original_cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.object(file_hasher, "datetime") as clock, \
                     redirect_stderr(io.StringIO()):
                    clock.now.return_value.strftime.return_value = timestamp
                    self.assertEqual(file_hasher.main([str(root)]), 0)
                    original_report = first.read_bytes()
                    self.assertEqual(file_hasher.main([str(root)]), 0)
            finally:
                os.chdir(original_cwd)

            self.assertTrue(collision.is_symlink())
            self.assertEqual(target.read_text(encoding="utf-8"), "do not overwrite")
            self.assertEqual(first.read_bytes(), original_report)
            with first.open(encoding="utf-8", newline="") as stream:
                self.assertEqual([row["file_name"] for row in csv.DictReader(stream)],
                                 ["input"])
            with second.open(encoding="utf-8", newline="") as stream:
                self.assertEqual({row["file_name"] for row in csv.DictReader(stream)},
                                 {"input", first.name})

    def test_default_output_access_is_checked_before_scanning(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(file_hasher.tempfile, "TemporaryFile",
                              side_effect=PermissionError("output denied")), \
                 patch.object(file_hasher, "collect") as collect, \
                 redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(file_hasher.main([temp]), 1)
            collect.assert_not_called()
            self.assertIn("output denied", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

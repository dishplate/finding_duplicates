import csv
import hashlib
import tempfile
import unittest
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
                self.assertEqual(file_hasher.main([str(root), "-o", str(output)]), 0)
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


if __name__ == "__main__":
    unittest.main()

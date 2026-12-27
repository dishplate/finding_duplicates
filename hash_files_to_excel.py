#!/usr/bin/env python3
"""Recursively hash files and write the inventory to an Excel workbook.

Compatible with Python 3.8.15. Requires openpyxl:

    pip install openpyxl

Example:

    python hash_files_to_excel.py /path/to/folder -o file_hashes.xlsx
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from typing import Iterator, Optional, Tuple

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
except ImportError:
    sys.stderr.write(
        "openpyxl is required. Install it with: pip install openpyxl\n"
    )
    sys.exit(1)


CHUNK_SIZE = 1024 * 1024
HEADERS = ("file_path", "file_name", "md5", "size_bytes", "error")


def md5_file(path: str) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Return (hex digest, size in bytes, error message)."""
    hasher = hashlib.md5()
    size = 0
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                hasher.update(chunk)
    except OSError as exc:
        return None, None, str(exc)
    return hasher.hexdigest(), size, None


def iter_files(root: str, follow_symlinks: bool) -> Iterator[str]:
    """Yield file paths under root. Directory symlinks are never followed."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if not follow_symlinks:
            dirnames[:] = [
                name
                for name in dirnames
                if not os.path.islink(os.path.join(dirpath, name))
            ]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if os.path.islink(path) and not follow_symlinks:
                continue
            if os.path.isfile(path):
                yield path


def write_workbook(rows: list, output_path: str) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "file_hashes"
    sheet.append(list(HEADERS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)

    for row in rows:
        sheet.append(list(row))

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = "A1:E{0}".format(max(sheet.max_row, 1))

    widths = (80, 40, 34, 14, 40)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    parent = os.path.dirname(os.path.abspath(output_path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    workbook.save(output_path)


def collect(root: str, output_path: str, follow_symlinks: bool) -> list:
    output_abs = os.path.abspath(output_path)
    rows = []
    count = 0
    for path in iter_files(root, follow_symlinks):
        abs_path = os.path.abspath(path)
        if abs_path == output_abs:
            continue
        digest, size, error = md5_file(abs_path)
        rows.append(
            (
                abs_path,
                os.path.basename(abs_path),
                digest or "",
                size if size is not None else "",
                error or "",
            )
        )
        count += 1
        if count % 500 == 0:
            print("hashed {0} files...".format(count), file=sys.stderr)
    return rows


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Recursively list files, compute an MD5 hash for each, "
            "and export the results to an Excel file."
        )
    )
    parser.add_argument(
        "folder",
        help="Folder to scan recursively.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="file_hashes.xlsx",
        help="Excel file to write (default: file_hashes.xlsx).",
    )
    parser.add_argument(
        "--follow-symlinks",
        action="store_true",
        help="Hash symlink targets. Directory symlinks are still not followed.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    root = os.path.abspath(args.folder)
    if not os.path.isdir(root):
        sys.stderr.write("Not a folder: {0}\n".format(root))
        return 1

    print("Scanning {0}".format(root), file=sys.stderr)
    rows = collect(root, args.output, args.follow_symlinks)
    write_workbook(rows, args.output)
    print(
        "Wrote {0} file(s) to {1}".format(len(rows), os.path.abspath(args.output)),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

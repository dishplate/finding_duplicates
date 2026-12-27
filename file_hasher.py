#!/usr/bin/env python3
"""Recursively hash files and write the inventory to a CSV file.

Files with matching SHA-256 hashes appear together first, followed by unique files
and then files that could not be hashed. Every matching file is marked "duplicate".

Compatible with Python 3.8.15. No third-party packages are required.

Example:

    python file_hasher.py /path/to/folder -o file_hashes.csv
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import os
import sys
from typing import Iterator, Optional, Tuple

CHUNK_SIZE = 1024 * 1024
HEADERS = ("file_path", "file_name", "sha256", "size_bytes", "error", "duplicate")


def sha256_file(path: str) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Return (hex digest, size in bytes, error message)."""
    hasher = hashlib.sha256()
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


def write_csv(rows: list, output_path: str) -> None:
    counts = Counter(row[2] for row in rows if row[2])
    rows = sorted(
        rows,
        key=lambda row: (
            0 if row[2] and counts[row[2]] > 1 else 1 if row[2] else 2,
            row[2],
            row[0],
        ),
    )
    parent = os.path.dirname(os.path.abspath(output_path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(output_path, "w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(HEADERS)
        for row in rows:
            marker = "duplicate" if row[2] and counts[row[2]] > 1 else ""
            writer.writerow((*row, marker))


def collect(root: str, output_path: str, follow_symlinks: bool) -> list:
    output_abs = os.path.abspath(output_path)
    rows = []
    count = 0
    for path in iter_files(root, follow_symlinks):
        abs_path = os.path.abspath(path)
        if abs_path == output_abs:
            continue
        digest, size, error = sha256_file(abs_path)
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
            "Recursively list files, compute a SHA-256 hash for each, "
            "and export the results to a CSV file."
        )
    )
    parser.add_argument(
        "folder",
        help="Folder to scan recursively.",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="file_hashes.csv",
        help="CSV file to write (default: file_hashes.csv).",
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
    write_csv(rows, args.output)
    print(
        "Wrote {0} file(s) to {1}".format(len(rows), os.path.abspath(args.output)),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Recursively hash files and write the inventory to a CSV file.

Files with matching SHA-256 hashes appear together first, followed by unique files
and then files that could not be hashed. Every matching file is marked "duplicate".
Matching hashes do not guarantee files are safe to delete: empty files, hard links,
and followed symlinks can match, and deleting a symlink target breaks the link.

Scan errors are reported in the CSV and on stderr; an incomplete scan exits with
status 1. Directory symlinks are not followed. With --follow-symlinks, file links
can point outside the scanned folder.

By default, the CSV is created in the current directory with a timestamped,
unique filename. An explicitly specified output file is overwritten without
confirmation, including the target of an output symlink. Previous reports inside
the scanned folder are included in later scans. Reading may update access times
or download cloud-only files. The CSV contains full paths and may contain personal
information.

The CSV preserves Linux filenames, including undecodable bytes, using UTF-8 with
surrogateescape. Such output may not be valid UTF-8 for strict readers. In Python,
open it with encoding="utf-8", errors="surrogateescape", and newline="". Fields
are not protected against spreadsheet formulas; do not open reports containing
untrusted filenames directly in a spreadsheet.

Compatible with Python 3.8.15. No third-party packages are required.

Example:

    python file_hasher.py /path/to/folder -o file_hashes.csv
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
import hashlib
import os
import stat
import sys
import tempfile
from typing import Callable, Iterator, Optional, Tuple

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
        return None, None, str(exc) or exc.__class__.__name__
    return hasher.hexdigest(), size, None


def iter_files(
    root: str, follow_symlinks: bool, on_error: Callable[[OSError], None]
) -> Iterator[str]:
    """Yield file paths under root. Directory symlinks are never followed."""
    for dirpath, dirnames, filenames in os.walk(
        root, onerror=on_error, followlinks=False
    ):
        directories = []
        for name in dirnames:
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError as exc:
                on_error(exc)
                continue
            if not stat.S_ISLNK(info.st_mode):
                directories.append(name)
        dirnames[:] = directories
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    if not follow_symlinks:
                        continue
                    info = os.stat(path)
            except OSError as exc:
                on_error(exc)
                continue
            if stat.S_ISREG(info.st_mode):
                yield path


def check_output(output_path: Optional[str]) -> None:
    """Check output access without truncating an existing file."""
    if output_path is None:
        with tempfile.TemporaryFile(dir=os.getcwd()):
            pass
        return
    parent = os.path.dirname(os.path.abspath(output_path))
    if not os.path.isdir(parent):
        os.makedirs(parent)
    try:
        info = os.stat(output_path)
    except FileNotFoundError:
        with tempfile.TemporaryFile(dir=parent):
            pass
    else:
        if stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode):
            fd = os.open(output_path, os.O_WRONLY)
            os.close(fd)


def write_csv(rows: list, output_path: Optional[str]) -> str:
    counts = Counter(row[2] for row in rows if row[2])
    rows = sorted(
        rows,
        key=lambda row: (
            0 if row[2] and counts[row[2]] > 1 else 1 if row[2] else 2,
            row[2],
            row[0],
        ),
    )
    if output_path is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        suffix = 0
        while True:
            extra = "_{0}".format(suffix) if suffix else ""
            output_path = "file_hashes_{0}{1}.csv".format(timestamp, extra)
            try:
                output = open(
                    output_path, "x", newline="", encoding="utf-8",
                    errors="surrogateescape",
                )
            except FileExistsError:
                suffix += 1
            else:
                break
    else:
        parent = os.path.dirname(os.path.abspath(output_path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        output = open(
            output_path, "w", newline="", encoding="utf-8",
            errors="surrogateescape",
        )
    with output:
        writer = csv.writer(output)
        writer.writerow(HEADERS)
        for row in rows:
            marker = "duplicate" if row[2] and counts[row[2]] > 1 else ""
            writer.writerow((*row, marker))
    return output_path


def collect(root: str, output_path: Optional[str], follow_symlinks: bool) -> list:
    output_abs = os.path.abspath(output_path) if output_path is not None else None
    rows = []
    count = 0

    def report_error(exc: OSError) -> None:
        path = os.path.abspath(exc.filename or root)
        error = str(exc) or exc.__class__.__name__
        print("Cannot scan {0}: {1}".format(path, error), file=sys.stderr)
        rows.append((path, os.path.basename(path), "", "", error))

    for path in iter_files(root, follow_symlinks, report_error):
        abs_path = os.path.abspath(path)
        if abs_path == output_abs:
            continue
        digest, size, error = sha256_file(abs_path)
        if error:
            print("Cannot read {0}: {1}".format(abs_path, error), file=sys.stderr)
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
        help="CSV file to write (default: timestamped file in the current directory).",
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
    root_error = None
    try:
        root_info = os.stat(root)
    except OSError as exc:
        root_error = exc
    else:
        if not stat.S_ISDIR(root_info.st_mode):
            sys.stderr.write("Not a folder: {0}\n".format(root))
            return 1

    try:
        check_output(args.output)
    except OSError as exc:
        print("Cannot write output: {0}".format(exc), file=sys.stderr)
        return 1

    if root_error:
        error = str(root_error) or root_error.__class__.__name__
        print("Cannot scan {0}: {1}".format(root, error), file=sys.stderr)
        rows = [(root, os.path.basename(root), "", "", error)]
    else:
        print("Scanning {0}".format(root), file=sys.stderr)
        rows = collect(root, args.output, args.follow_symlinks)

    try:
        output_path = write_csv(rows, args.output)
    except OSError as exc:
        print("Cannot write output: {0}".format(exc), file=sys.stderr)
        return 1
    incomplete = any(row[4] for row in rows)
    print(
        "Wrote {0} row(s) to {1}{2}".format(
            len(rows), os.path.abspath(output_path), " (incomplete scan)" if incomplete else ""
        ),
        file=sys.stderr,
    )
    return 1 if incomplete else 0


if __name__ == "__main__":
    sys.exit(main())

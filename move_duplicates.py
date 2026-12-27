#!/usr/bin/env python3
"""Move the extra copies of duplicate files listed in a file_hasher.py report.

One copy of each SHA-256 group stays where it is: the first full path in
character order (uppercase sorts before lowercase). A copy inside #recycle or
@eaDir is kept only when no normal copy can be verified. Every other copy moves
to DEST followed by its full original path, so /volume1/a/b.jpg becomes
DEST/volume1/a/b.jpg.

Nothing changes unless --execute is given:

    python3 move_duplicates.py report.csv /volume1/dupes              # preview
    python3 move_duplicates.py report.csv /volume1/dupes --execute    # move
    python3 move_duplicates.py --undo move_log_X.csv                  # preview
    python3 move_duplicates.py --undo move_log_X.csv --execute        # restore

--execute writes move_log_<timestamp>.csv in the current directory. Keep it,
because --undo needs it. Files are rehashed before they are moved or restored,
and existing files are never overwritten. Empty files and Synology metadata
listed as duplicates are moved too. Emptied folders are left in place. Across
file systems (including Synology shared folders) files are copied, verified and
then removed, so ownership and ACLs may not carry over. A DEST inside the
scanned folder is included in later scans.

Compatible with Python 3.8.15. No third-party packages are required.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
import errno
import os
import shutil
import stat
import sys
import tempfile
from typing import Optional

from file_hasher import sha256_file

LOG_HEADERS = ("source", "destination", "sha256", "size_bytes")
LOW_PRIORITY_DIRS = {"#recycle", "@eaDir"}
CSV_OPTIONS = {"newline": "", "encoding": "utf-8", "errors": "surrogateescape"}


def read_csv(path: str, required: tuple) -> list:
    with open(path, **CSV_OPTIONS) as handle:
        reader = csv.DictReader(handle)
        missing = set(required) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(
                "{0} is missing column(s): {1}".format(path, ", ".join(sorted(missing)))
            )
        return list(reader)


def load_groups(report: str) -> dict:
    """Return {sha256: [(path, size), ...]} with each group in keep order."""
    groups = {}
    for row in read_csv(report, ("file_path", "sha256", "size_bytes", "duplicate")):
        if row["duplicate"] != "duplicate" or row.get("error") or not row["sha256"]:
            continue
        groups.setdefault(row["sha256"], {})[row["file_path"]] = int(row["size_bytes"])
    return {
        digest: sorted(
            files.items(),
            key=lambda item: (
                bool(LOW_PRIORITY_DIRS.intersection(item[0].split(os.sep))),
                item[0],
            ),
        )
        for digest, files in groups.items()
    }


def is_within(path: str, folder: str) -> bool:
    folder = os.path.realpath(folder)
    return os.path.commonpath([os.path.realpath(path), folder]) == folder


def check_file(path: str, digest: str, size: int, rehash: bool) -> Optional[str]:
    """Return why the file cannot be trusted, or None if it matches the report."""
    if not os.path.isabs(path) or ".." in path.split(os.sep):
        return "not a plain absolute path"
    try:
        info = os.lstat(path)
    except OSError as exc:
        return exc.strerror or str(exc)
    if not stat.S_ISREG(info.st_mode):
        return "not a regular file (symlink or special file)"
    if info.st_size != size:
        return "size changed since the report"
    if rehash:
        actual, _, error = sha256_file(path)
        if error:
            return error
        if actual != digest:
            return "contents changed since the report"
    return None


def move_file(source: str, destination: str, digest: str) -> None:
    """Move a file without ever replacing an existing one."""
    if os.path.lexists(destination):
        raise FileExistsError(errno.EEXIST, "destination already exists", destination)
    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    try:
        os.rename(source, destination)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise

    handle, temporary = tempfile.mkstemp(prefix=".moving-", dir=parent)
    os.close(handle)
    try:
        shutil.copy2(source, temporary)
        actual, _, error = sha256_file(temporary)
        if error or actual != digest:
            raise OSError("copy failed verification: {0}".format(error or "hash mismatch"))
        if os.path.lexists(destination):
            raise FileExistsError(
                errno.EEXIST, "destination already exists", destination
            )
        os.rename(temporary, destination)
    finally:
        if os.path.lexists(temporary):
            os.remove(temporary)
    try:
        os.remove(source)
    except OSError:
        # Keep a single copy: the original could not be removed.
        os.remove(destination)
        raise


def open_log() -> tuple:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = os.path.abspath("move_log_{0}.csv".format(timestamp))
    return path, open(path, "x", **CSV_OPTIONS)


def report_problem(kind: str, path: str, reason: str) -> None:
    print("{0}: {1}: {2}".format(kind, path, reason), file=sys.stderr)


def move_duplicates(report: str, destination_root: str, execute: bool) -> int:
    groups = load_groups(report)
    destination_root = os.path.abspath(destination_root)
    if os.path.exists(destination_root) and not os.path.isdir(destination_root):
        raise ValueError("Not a folder: {0}".format(destination_root))

    log_path, log = None, None
    moved = moved_bytes = skipped = errors = 0
    try:
        if execute:
            log_path, log = open_log()
            writer = csv.writer(log)
            writer.writerow(LOG_HEADERS)
            print("Log (needed for --undo): {0}".format(log_path), flush=True)

        for digest, files in groups.items():
            candidates = []
            for path, size in files:
                if is_within(path, destination_root):
                    report_problem("Skipped", path, "already in the destination")
                    skipped += 1
                else:
                    candidates.append((path, size))

            keeper = None
            while candidates:
                path, size = candidates.pop(0)
                reason = check_file(path, digest, size, execute)
                if reason is None:
                    keeper = path
                    break
                report_problem("Skipped", path, reason)
                skipped += 1
            if keeper is None or not candidates:
                continue

            keeper_printed = False
            for path, size in candidates:
                reason = check_file(path, digest, size, execute)
                if reason is None and os.path.samefile(path, keeper):
                    reason = "same file as the kept copy (hard link or alias)"
                target = os.path.join(destination_root, path.lstrip(os.sep))
                if reason is None and os.path.lexists(target):
                    reason = "destination already exists: {0}".format(target)
                if reason:
                    report_problem("Skipped", path, reason)
                    skipped += 1
                    continue

                if not keeper_printed:
                    print("Keep: {0}".format(keeper))
                    keeper_printed = True
                if execute:
                    # Logged first so an interrupted move can still be undone.
                    writer.writerow((path, target, digest, size))
                    log.flush()
                    os.fsync(log.fileno())
                    try:
                        move_file(path, target, digest)
                    except OSError as exc:
                        report_problem("Error", path, str(exc))
                        errors += 1
                        continue
                print("  {0}: {1} -> {2}".format(
                    "Moved" if execute else "Would move", path, target))
                moved += 1
                moved_bytes += size
    finally:
        if log:
            log.close()

    print("\n{0} {1} file(s), {2:,} bytes. Skipped {3}. Errors {4}.".format(
        "Moved" if execute else "Would move", moved, moved_bytes, skipped, errors))
    if execute:
        print("Log (needed for --undo): {0}".format(log_path))
    else:
        print("Preview only. Nothing changed. Add --execute to move the files.")
    return 1 if errors else 0


def undo(log_path: str, execute: bool) -> int:
    restored = skipped = errors = 0
    for row in reversed(read_csv(log_path, LOG_HEADERS)):
        source, moved_to = row["source"], row["destination"]
        digest, size = row["sha256"], int(row["size_bytes"])
        if not os.path.lexists(moved_to) and os.path.lexists(source):
            continue  # never moved, or already restored
        reason = check_file(moved_to, digest, size, execute)
        if reason is None and os.path.lexists(source):
            reason = "a file already exists at the original path: {0}".format(source)
        if reason:
            report_problem("Skipped", moved_to, reason)
            skipped += 1
            continue
        if execute:
            try:
                move_file(moved_to, source, digest)
            except OSError as exc:
                report_problem("Error", moved_to, str(exc))
                errors += 1
                continue
        print("{0}: {1} -> {2}".format(
            "Restored" if execute else "Would restore", moved_to, source))
        restored += 1

    print("\n{0} {1} file(s). Skipped {2}. Errors {3}.".format(
        "Restored" if execute else "Would restore", restored, skipped, errors))
    if not execute:
        print("Preview only. Nothing changed. Add --execute to restore the files.")
    return 1 if errors or skipped else 0


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Move extra duplicate copies listed in a file_hasher.py report."
    )
    parser.add_argument("report", nargs="?", help="CSV written by file_hasher.py.")
    parser.add_argument("destination", nargs="?", help="Folder to move duplicates into.")
    parser.add_argument("--undo", metavar="LOG", help="Restore files from a move log.")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually move files. Without this, only preview.",
    )
    args = parser.parse_args(argv)
    if args.undo and (args.report or args.destination):
        parser.error("--undo cannot be combined with a report or destination")
    if not args.undo and not (args.report and args.destination):
        parser.error("give a report and a destination folder, or --undo LOG")
    return args


def main(argv: Optional[list] = None) -> int:
    # Undecodable Linux filename bytes must not crash console output.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = parse_args(argv)
    try:
        if args.undo:
            return undo(args.undo, args.execute)
        return move_duplicates(args.report, args.destination, args.execute)
    except (OSError, ValueError, csv.Error) as exc:
        print("Error: {0}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

# finding_duplicates

Find duplicate files in a folder tree, then move the extra copies somewhere else
so you can review them. Nothing is deleted.

| Script | What it does |
| --- | --- |
| `file_hasher.py` | Scans a folder and writes a CSV report that groups duplicates |
| `move_duplicates.py` | Reads that report and moves the extra copies, with undo |

## Requirements

- Python 3.8 (tested on 3.8.15). No third-party packages.
- Linux, including Synology DSM. Windows is not supported or tested.

## Getting the scripts

On GitHub, choose **Code → Download ZIP**, or clone the repository:

```bash
git clone https://github.com/dishplate/finding_duplicates.git
```

The repository uses Git's SHA-256 object format, so cloning needs a recent Git
(2.42 or later is recommended). If your Git is older, download the ZIP.

Keep both scripts in the same folder, because `move_duplicates.py` imports
`file_hasher.py`.

## Quick start

The examples scan `/volume1/photos`. Replace it with your own folder, and put
quotes around paths that contain spaces.

```bash
# 1. Scan and write a report
python3 file_hasher.py /volume1/photos

# 2. Preview the moves (changes nothing)
python3 move_duplicates.py file_hashes_<timestamp>.csv /volume1/duplicates_moved

# 3. Move the files
python3 move_duplicates.py file_hashes_<timestamp>.csv /volume1/duplicates_moved --execute
```

## 1. Find duplicates

```bash
python3 file_hasher.py FOLDER [-o OUTPUT] [--follow-symlinks]
```

| Option | Meaning |
| --- | --- |
| `-o`, `--output` | Report filename. **An existing file is overwritten without asking.** |
| `--follow-symlinks` | Also hash the targets of file links. Folder links are never followed. |

Without `-o`, each run writes a new `file_hashes_<timestamp>.csv` in the current
folder.

### Report columns

| Column | Meaning |
| --- | --- |
| `file_path` | Full path of the file |
| `file_name` | Filename only |
| `sha256` | Hash of the file contents |
| `size_bytes` | File size in bytes |
| `error` | Why the file or folder could not be read, otherwise blank |
| `duplicate` | `duplicate` if another file has the same hash, otherwise blank |

Duplicates are listed first, grouped together, followed by unique files and then
errors. The script exits with status 1 if anything could not be read, so check
the `error` column before trusting that the report is complete.

## 2. Move the duplicates

```bash
python3 move_duplicates.py REPORT DESTINATION [--execute]
```

Without `--execute`, the script only shows what it would do.

### Which copy stays

One copy of each group stays where it is: the **first full path in character
order**. Uppercase letters sort before lowercase, so `/volume1/photos/Sorted/a.jpg`
is kept over `/volume1/photos/new/a.jpg`. Copies inside `#recycle` or `@eaDir`
are kept only if no normal copy exists.

### Where files go

The full original path is recreated inside the destination:

```text
/volume1/photos/new/2019/a.jpg
/volume1/duplicates_moved/volume1/photos/new/2019/a.jpg
```

### Safety checks

- Files are rehashed before moving. Changed or missing files are skipped.
- Existing files are never overwritten.
- Symlinks and hard links to the kept copy are left alone.
- Every move is recorded in `move_log_<timestamp>.csv` in the current folder.

The preview only checks that files exist and sizes match, so `--execute` may skip
a few files that the preview listed.

## 3. Undo a move

Use the log created by `--execute`. Keep it until you are sure you no longer need
to restore anything.

```bash
python3 move_duplicates.py --undo move_log_<timestamp>.csv              # preview
python3 move_duplicates.py --undo move_log_<timestamp>.csv --execute    # restore
```

Undo never overwrites a file that now exists at the original location.

## Before you use `--execute`

- **Review the preview**, and have a backup of anything you cannot replace.
- **Everything marked `duplicate` is moved**, including empty files, `.json`
  sidecar files and Synology `@eaDir` metadata. A photo and its sidecar are
  matched separately, so they can end up in different places.
- **Choose the destination carefully.** If it is inside the scanned folder, later
  reports include the moved files, so always reuse the **same** destination. With
  a different one, an already-moved copy could be chosen as the copy to keep.
- **Moving between file systems or Synology shared folders** copies, verifies and
  then removes each file. It is slower and can lose metadata (see below).
- Emptied folders are left in place.

## Important: dates, EXIF data and permissions

EXIF data is stored inside the file, so it is kept. What else survives depends on
whether the destination is on the same file system as the original:

| What | Same file system (rename) | Different file system or shared folder (copy, then remove) |
| --- | --- | --- |
| EXIF data | Kept | Kept, and the copy is hash-checked |
| Modification date | Kept | Kept, if the destination supports it |
| File system creation date | Kept | **Lost**, because the copy is a new file |
| Owner and group | Kept | **Can change** |
| ACLs | Kept | **May be lost** |

- **To keep the most metadata, use a destination inside the same shared folder**
  as the files, for example `/volume1/photos/duplicates_moved` when scanning
  `/volume1/photos`, and reuse that destination on later runs.
- **Undo cannot recover what a copy lost.** It restores the contents and
  modification date, but not necessarily the creation date, owner or ACLs.
- **Recreated folders are new**, so they do not take the original folders' dates
  or permissions.
- **Windows and macOS may show a different creation date** from the one Linux
  reports, so try one file first.

To check, run `stat` on a file before moving it and again on the moved copy, then
compare `Modify`, `Birth` (the creation date, shown as `-` if unavailable), `Uid`
and `Gid`:

```bash
stat "/volume1/photos/example.jpg"
```

## Privacy and spreadsheets

- Reports and move logs contain full file paths, which may include personal
  information. Do not commit them to a public repository.
- Filenames are written exactly as they are. A name starting with `=`, `+`, `-`
  or `@` may run as a formula in a spreadsheet, so do not open reports containing
  untrusted filenames directly in Excel or similar.
- Linux filenames that are not valid UTF-8 are preserved byte for byte. To read
  such a report in Python, use `encoding="utf-8", errors="surrogateescape"`.

## Running the tests

```bash
python3 -m unittest -v test_file_hasher test_move_duplicates
```

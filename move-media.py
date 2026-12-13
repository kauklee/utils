#!/usr/bin/env python
"""Organize media files prefixed with 'YYYY_MO_DD_ ' into 'YYYY_MO_DD' folders."""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

PREFIX_PATTERN = re.compile(r"^(\d{4}_\d{2}_\d{2})_")


def resolve_destination_path(dest_dir: Path, filename: str) -> Path:
    """Return a non-colliding destination path inside dest_dir."""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate

    base = Path(filename)
    stem, suffix = base.stem, base.suffix
    counter = 1
    while True:
        alt = dest_dir / f"{stem}_{counter}{suffix}"
        if not alt.exists():
            return alt
        counter += 1


def organize_directory(source_dir: Path, apply: bool) -> None:
    if not source_dir.is_dir():
        raise NotADirectoryError(f"Directory not found: {source_dir}")

    matched_count = 0
    skipped_count = 0

    for entry in sorted(source_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue

        match = PREFIX_PATTERN.match(entry.name)
        if not match:
            skipped_count += 1
            continue

        matched_count += 1
        date_folder = match.group(1)
        dest_dir = source_dir / date_folder
        dest_file = resolve_destination_path(dest_dir, entry.name)

        action = "MOVE" if apply else "WOULD MOVE"
        print(f"[{action}] {entry.name} -> {date_folder}/{dest_file.name}")

        if apply:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(entry), str(dest_file))

    mode_label = "Applied" if apply else "Previewed"
    print(
        f"\n{mode_label} {matched_count} matching file(s); "
        f"ignored {skipped_count} non-matching file(s)."
    )
    if not apply and matched_count > 0:
        print("Run with --apply to execute these changes.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Move files prefixed with 'YYYY_MO_DD_ ' into 'YYYY_MO_DD' subdirectories."
    )
    parser.add_argument(
        "directory",
        nargs="?",
        default=".",
        type=Path,
        help="Target directory to organize (default: current directory)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually move files and create folders (default is dry-run preview)",
    )
    args = parser.parse_args()
    organize_directory(args.directory.resolve(), apply=args.apply)


if __name__ == "__main__":
    main()

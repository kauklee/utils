#!/usr/bin/env python
# Rename photos and videos using EXIF metadata

import argparse
from datetime import datetime
from pathlib import Path
import re
import shutil
import subprocess
from typing import Optional, Tuple

from PIL import Image
import reverse_geocode

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".heif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp"}

EXIF_IFD_TAG = 0x8769  # ExifOffset
GPS_IFD_TAG = 0x8825   # GPSInfo


def parse_exif_datetime(raw_value: object) -> Optional[datetime]:
    """Parse common EXIF or ISO/media date strings into a naive datetime."""
    if not raw_value:
        return None
    if isinstance(raw_value, bytes):
        raw_value = raw_value.decode("utf-8", errors="ignore").strip("\x00").strip()
    if not isinstance(raw_value, str):
        return None

    cleaned = raw_value.strip()
    formats = [
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(cleaned, fmt)
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            return dt
        except ValueError:
            continue
    return None


def _to_8_chars(raw_text: Optional[str]) -> Optional[str]:
    if not raw_text:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9]", "", raw_text).upper()
    if not cleaned:
        return None
    return cleaned[:8].ljust(8, "_")


def sanitize_location_fallback(raw_loc: Optional[str]) -> str:
    """Return an 8-character LLLLLLLL fallback token when city/country is unavailable."""
    token = _to_8_chars(raw_loc)
    return token if token else "NOLOC___"


def _rational_to_float(val: object) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if hasattr(val, "numerator") and hasattr(val, "denominator"):
        return float(val.numerator) / float(val.denominator) if val.denominator else None
    if isinstance(val, tuple) and len(val) == 2:
        num, den = val
        return float(num) / float(den) if den else None
    return None


def _gps_ifd_to_lat_lon(gps_ifd: dict) -> Optional[Tuple[float, float]]:
    """Convert EXIF GPS IFD into signed (latitude, longitude) decimal degrees."""
    lat = gps_ifd.get(2)      # GPSLatitude
    lat_ref = gps_ifd.get(1)  # GPSLatitudeRef
    lon = gps_ifd.get(4)      # GPSLongitude
    lon_ref = gps_ifd.get(3)  # GPSLongitudeRef

    if not (lat and lat_ref and lon and lon_ref):
        return None

    try:
        lat_deg = _rational_to_float(lat[0])
        lat_min = _rational_to_float(lat[1]) or 0.0
        lat_sec = _rational_to_float(lat[2]) if len(lat) > 2 else 0.0
        lat_sec = lat_sec or 0.0

        lon_deg = _rational_to_float(lon[0])
        lon_min = _rational_to_float(lon[1]) or 0.0
        lon_sec = _rational_to_float(lon[2]) if len(lon) > 2 else 0.0
        lon_sec = lon_sec or 0.0

        if lat_deg is None or lon_deg is None:
            return None

        lat_val = lat_deg + (lat_min / 60.0) + (lat_sec / 3600.0)
        lon_val = lon_deg + (lon_min / 60.0) + (lon_sec / 3600.0)

        lat_hem = (lat_ref.decode() if isinstance(lat_ref, bytes) else str(lat_ref)).strip().upper()
        lon_hem = (lon_ref.decode() if isinstance(lon_ref, bytes) else str(lon_ref)).strip().upper()

        if lat_hem == "S":
            lat_val = -lat_val
        if lon_hem == "W":
            lon_val = -lon_val

        return lat_val, lon_val
    except Exception:
        return None


def _gps_to_compact_token(lat_val: float, lon_val: float) -> str:
    lat_hem = "N" if lat_val >= 0 else "S"
    lon_hem = "E" if lon_val >= 0 else "W"
    return f"{int(round(abs(lat_val) * 100)):04d}{lat_hem}{int(round(abs(lon_val) * 100)):05d}{lon_hem}"


def resolve_location_segment(
    coords: Optional[Tuple[float, float]],
    raw_text_loc: Optional[str],
) -> str:
    """
    Return CCCCCCCC_TTTTTTTT if reverse geocoding finds both city and country.
    Otherwise fall back to LLLLLLLL (compact GPS token or sanitized text/NOLOC___).
    """
    if coords is not None:
        try:
            match = reverse_geocode.get(coords)
            if isinstance(match, dict):
                city_code = _to_8_chars(match.get("city"))
                country_code = _to_8_chars(match.get("country"))
                if city_code and country_code:
                    return f"{city_code}_{country_code}"
        except Exception:
            pass

        return sanitize_location_fallback(_gps_to_compact_token(coords[0], coords[1]))

    return sanitize_location_fallback(raw_text_loc)


def extract_photo_metadata(path: Path) -> Tuple[bool, Optional[datetime], str]:
    """
    Returns (has_exif, chosen_datetime, location_segment).
    Date priority: taken -> creation -> modified in EXIF.
    If no EXIF exists, returns (False, None, "NOLOC___").
    """
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return False, None, "NOLOC___"

            exif_ifd = exif.get_ifd(EXIF_IFD_TAG) if EXIF_IFD_TAG in exif else {}
            gps_ifd = exif.get_ifd(GPS_IFD_TAG) if GPS_IFD_TAG in exif else {}

            # 1. Taken date (DateTimeOriginal = 36867 / 0x9003)
            taken_dt = parse_exif_datetime(exif_ifd.get(36867) or exif.get(36867))

            # 2. Creation date (DateTimeDigitized = 36868 / 0x9004)
            created_dt = parse_exif_datetime(exif_ifd.get(36868) or exif.get(36868))

            # 3. Modified date in EXIF (DateTime = 306 / 0x0132)
            modified_dt = parse_exif_datetime(exif.get(306) or exif_ifd.get(306))

            chosen_dt = taken_dt or created_dt or modified_dt

            coords = _gps_ifd_to_lat_lon(gps_ifd)
            loc_raw = exif.get(270)  # ImageDescription
            if isinstance(loc_raw, bytes):
                loc_raw = loc_raw.decode("utf-8", errors="ignore").strip("\x00").strip()

            location_segment = resolve_location_segment(coords, loc_raw)

            has_any_exif = bool(chosen_dt or coords or loc_raw or len(exif) > 0)
            if not has_any_exif:
                return False, None, "NOLOC___"

            return True, chosen_dt, location_segment
    except Exception:
        return False, None, "NOLOC___"


def _parse_iso6709_coords(loc_str: Optional[str]) -> Optional[Tuple[float, float]]:
    """Parse ISO 6709 strings like '+37.7749-122.4194/' into (lat, lon)."""
    if not loc_str:
        return None
    m = re.match(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", loc_str.strip())
    if not m:
        return None
    try:
        return float(m.group(1)), float(m.group(2))
    except ValueError:
        return None


def extract_video_metadata(path: Path) -> Tuple[bool, Optional[datetime], str]:
    """Extract creation/modification metadata from video via ffprobe if available."""
    if not shutil.which("ffprobe"):
        return False, None, "NOLOC___"

    try:
        cmd = [
            "ffprobe",
            "-v",
            "quiet",
            "-show_entries",
            "format_tags=creation_time,com.apple.quicktime.creationdate,location",
            "-of",
            "default=noprint_wrappers=1",
            str(path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode != 0 or not result.stdout.strip():
            return False, None, "NOLOC___"

        tags = {}
        for line in result.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                tags[k.strip()] = v.strip()

        if not tags:
            return False, None, "NOLOC___"

        taken_or_created = parse_exif_datetime(
            tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")
        )
        raw_loc = tags.get("location")
        coords = _parse_iso6709_coords(raw_loc)
        location_segment = resolve_location_segment(coords, raw_loc)
        return True, taken_or_created, location_segment
    except Exception:
        return False, None, "NOLOC___"


def build_base_name(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in PHOTO_EXTENSIONS:
        has_meta, dt, loc_segment = extract_photo_metadata(path)
    elif ext in VIDEO_EXTENSIONS:
        has_meta, dt, loc_segment = extract_video_metadata(path)
    else:
        has_meta, dt, loc_segment = False, None, "NOLOC___"

    if not has_meta or dt is None:
        return "2000_01_01_NOEXIF"

    return f"{dt:%Y_%m_%d_%H%M%S}_{loc_segment}"


def rename_media_directory(directory: Path, apply: bool = False) -> None:
    if not directory.is_dir():
        raise NotADirectoryError(f"Directory does not exist: {directory}")

    all_media_exts = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS
    files = sorted(
        [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in all_media_exts],
        key=lambda p: p.name.lower(),
    )

    grouped: dict[str, list[Path]] = {}
    for file_path in files:
        base = build_base_name(file_path)
        grouped.setdefault(base, []).append(file_path)

    existing_names = {p.name.lower() for p in directory.iterdir()}

    for base, group_files in grouped.items():
        if len(group_files) == 1:
            candidate_name = f"{base}{group_files[0].suffix.lower()}"
            if candidate_name.lower() in existing_names and (existing_names - {group_files[0].name.lower()}):
                counter = 1
                while True:
                    new_name = f"{base}_{counter:04d}{group_files[0].suffix.lower()}"
                    if new_name.lower() not in existing_names:
                        break
                    counter += 1
            else:
                new_name = candidate_name

            _execute_rename(group_files[0], directory / new_name, apply=apply)
            existing_names.discard(group_files[0].name.lower())
            existing_names.add(new_name.lower())
        else:
            counter = 1
            for src_path in group_files:
                ext = src_path.suffix.lower()
                while True:
                    new_name = f"{base}_{counter:04d}{ext}"
                    counter += 1
                    if new_name.lower() not in existing_names or new_name.lower() == src_path.name.lower():
                        break
                _execute_rename(src_path, directory / new_name, apply=apply)
                existing_names.discard(src_path.name.lower())
                existing_names.add(new_name.lower())


def _execute_rename(src: Path, dst: Path, apply: bool) -> None:
    if src == dst:
        print(f"[SKIP] Already named: {src.name}")
        return
    mode = "RENAME" if apply else "DRY-RUN"
    print(f"[{mode}] {src.name}  ->  {dst.name}")
    if apply:
        src.rename(dst)


def main() -> None:
    parser = argparse.ArgumentParser(description="Rename photos and videos using EXIF/metadata.")
    parser.add_argument("directory", type=Path, help="Target directory containing photos and videos")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually rename files on disk (default is dry-run preview)",
    )
    args = parser.parse_args()
    rename_media_directory(args.directory, apply=args.apply)


if __name__ == "__main__":
    main()

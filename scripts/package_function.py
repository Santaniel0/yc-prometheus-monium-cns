"""Deterministically packages functions/alert_router into build/alert_router.zip."""

from __future__ import annotations

import argparse
import base64
import hashlib
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC_DIR = PROJECT_ROOT / "functions" / "alert_router"
DEFAULT_OUT_ZIP = PROJECT_ROOT / "build" / "alert_router.zip"
REQUIRED_FILES = ("index.py", "requirements.txt")


def build_function_zip(src_dir: Path = DEFAULT_SRC_DIR, out_zip: Path = DEFAULT_OUT_ZIP) -> dict[str, str | int]:
    for filename in REQUIRED_FILES:
        file_path = src_dir / filename
        if not file_path.is_file():
            raise FileNotFoundError(f"Required function file missing: {file_path}")

    out_zip.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for filename in sorted(REQUIRED_FILES):
            file_path = src_dir / filename
            data = file_path.read_bytes()
            info = zipfile.ZipInfo(filename=filename, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)

    zip_bytes = out_zip.read_bytes()
    sha256_b64 = base64.b64encode(hashlib.sha256(zip_bytes).digest()).decode("ascii")
    return {
        "zip_path": str(out_zip),
        "size_bytes": len(zip_bytes),
        "sha256_base64": sha256_b64,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Package alert-router-to-cns Cloud Function into ZIP.")
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC_DIR, help="Function source directory.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_ZIP, help="Output ZIP file path.")
    args = parser.parse_args()

    result = build_function_zip(src_dir=args.src, out_zip=args.out)
    print(f"Built {result['zip_path']} ({result['size_bytes']} bytes, sha256_b64={result['sha256_base64']})")


if __name__ == "__main__":
    main()

"""Local-only screenshot preview. No image files, saved quotes, or entry writes."""

import re
import subprocess
import tempfile
from pathlib import Path

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MULTIPLIER = re.compile(r"(?<![\w.,$])([0-9]{1,5}(?:\.[0-9]{1,4})?)\s*[x×](?!\w)", re.I)


def read_image_text(raw: bytes) -> str:
    if not (raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
            or raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"):
        return ""
    script = Path(__file__).resolve().parents[2] / "scripts" / "ocr_image.swift"
    swift = Path("/usr/bin/swift")
    if not script.exists() or not swift.exists():
        return ""
    try:
        result = subprocess.run(
            [str(swift), str(script), "-"], input=raw, capture_output=True, timeout=25, check=False,
            env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "TMPDIR": tempfile.gettempdir(),
                 "SWIFT_MODULECACHE_PATH": str(Path(tempfile.gettempdir()) / "edgeiq-swift-cache"),
                 "CLANG_MODULE_CACHE_PATH": str(Path(tempfile.gettempdir()) / "edgeiq-clang-cache")},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.decode("utf-8", errors="replace").strip() if result.returncode == 0 else ""


def parse_power_quote(text: str) -> dict:
    if re.search(r"\bflex\b", text, re.I):
        return {"status": "flex", "candidates": []}
    if not re.search(r"\bpower(?:\s*play)?\b", text, re.I):
        return {"status": "missing_power", "candidates": []}
    values = list(dict.fromkeys(float(m.group(1)) for m in _MULTIPLIER.finditer(text) if float(m.group(1)) >= 1))
    if not values or len(values) > 12:
        return {"status": "unclear", "candidates": []}
    return {"status": "review", "candidates": values}

"""Reads text in pictures with Tesseract, when it is installed."""
import os
import shutil
import subprocess
from pathlib import Path

from . import Problem


def _exe():
    cmd = os.getenv("RAG_TESSERACT") or shutil.which("tesseract")
    if not cmd and os.name == "nt":
        cmd = str(Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe")
    return cmd if cmd and Path(cmd).is_file() else None


def available() -> bool:
    return _exe() is not None


def image_text(png: bytes) -> str:
    lang = os.getenv("RAG_OCR_LANG", "eng")
    try:
        proc = subprocess.run([_exe(), "stdin", "stdout", "-l", lang, "--psm", "6"], input=png,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=50, check=True)
        return proc.stdout.decode("utf-8").strip()
    except Exception:
        raise Problem("Reading the picture failed. Check Tesseract and its language packs.")

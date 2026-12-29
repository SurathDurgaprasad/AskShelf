from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_setup_installs_tesseract_only_when_missing_and_carries_on_without_it():
    lines = (ROOT / "Setup.cmd").read_text(encoding="utf-8").splitlines()
    [install] = [line for line in lines if "winget install" in line]
    assert "--id UB-Mannheim.TesseractOCR --exact --source winget" in install
    assert "ocr.available()" in install and "||" in install  # skipped when already there
    assert "exit /b" not in install  # a refused or failed install must not stop the setup
    assert "--accept" not in install  # any agreement is for the person at the screen

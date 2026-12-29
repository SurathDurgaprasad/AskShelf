@echo off
cd /d "%~dp0"
py -3.14 -m venv .venv || goto failed
.venv\Scripts\python -m pip install -r requirements.lock.txt || goto failed
rem Tesseract reads scanned pages and photos of text. Everything else works without it.
.venv\Scripts\python -c "from rag import ocr; raise SystemExit(0 if ocr.available() else 1)" || winget install --id UB-Mannheim.TesseractOCR --exact --source winget
.venv\Scripts\python -c "from rag import ocr; print('Scanned pages: ready.' if ocr.available() else 'Tesseract is not installed, so scanned pages cannot be read. Everything else works.')"
echo Setup finished. Double-click Start.cmd.
pause
exit /b 0

:failed
echo Setup did not finish. The message above says why.
pause
exit /b 1

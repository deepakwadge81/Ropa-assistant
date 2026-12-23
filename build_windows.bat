@echo off
REM Builds ROPA Assistant for Windows. Needs Python 3.10+ (python.org or Anaconda) on PATH.
REM Result: dist\ROPA Assistant\ROPA Assistant.exe and dist\ROPA-Assistant-Windows.zip
setlocal
cd /d "%~dp0"

echo [1/5] Creating a clean build environment (.venv)...
if not defined ROPA_VENV set "ROPA_VENV=.venv"
if not exist "%ROPA_VENV%" python -m venv "%ROPA_VENV%" || goto :fail
call "%ROPA_VENV%\Scripts\activate.bat" || goto :fail
python -m pip install --upgrade pip >nul
python -m pip install -r requirements-dev.txt || goto :fail

echo [2/5] Running the automated tests...
set QT_QPA_PLATFORM=offscreen
python -m pytest -q ropa_tool\tests -p no:cacheprovider || goto :fail
set QT_QPA_PLATFORM=

echo [3/5] Building the app...
if exist build rmdir /s /q build
if exist "dist\ROPA Assistant" rmdir /s /q "dist\ROPA Assistant"
pyinstaller --noconfirm ROPA_Assistant.spec || goto :fail

echo [4/5] Bundling OCR (Tesseract) if it is installed...
set "TESS=%ROPA_TESS%"
if not defined ROPA_TESS set "TESS=_deps\tesseract_runtime"
if not exist "%TESS%\tesseract.exe" set "TESS=%ProgramFiles%\Tesseract-OCR"
if exist "%TESS%\tesseract.exe" (
  xcopy "%TESS%" "dist\ROPA Assistant\tesseract\" /e /i /q /y >nul
  if not exist "dist\ROPA Assistant\tesseract\tessdata\hin.traineddata" echo    NOTE: Hindi OCR data missing - add hin.traineddata to tesseract\tessdata
) else (
  echo    NOTE: Tesseract not found - scanned PDFs/images will not be read. Install it, then rebuild.
)
copy /y "docs\QUICK-GUIDE.txt" "dist\ROPA Assistant\ROPA Assistant - Quick Guide.txt" >nul

echo [5/5] Zipping for sharing...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\ROPA Assistant' -DestinationPath 'dist\ROPA-Assistant-Windows.zip' -Force" || goto :fail

echo.
echo Done: dist\ROPA-Assistant-Windows.zip
exit /b 0
:fail
echo BUILD FAILED - see messages above.
exit /b 1

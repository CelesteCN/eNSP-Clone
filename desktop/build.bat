@echo off
setlocal
cd /d "%~dp0"
.venv\Scripts\pyinstaller.exe --noconfirm --clean --distpath dist --workpath build eNSP-Clone.spec
echo BUILD_EXIT=%ERRORLEVEL%

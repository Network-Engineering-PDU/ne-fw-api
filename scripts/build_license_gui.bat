@echo off
rem Build the PowerIT Easy License Generator as one Windows program:
rem   dist\PowerIT-License-Generator.exe
rem Needs Python 3.8+ from python.org (tick "Add python.exe to PATH").
setlocal
cd /d "%~dp0\.."
py -3 -m venv build\license-gui-venv || python -m venv build\license-gui-venv || goto :error
call build\license-gui-venv\Scripts\activate.bat || goto :error
python -m pip install --quiet --upgrade pip
python -m pip install --quiet "cryptography>=3.4" "pyinstaller>=6.10" || goto :error
pyinstaller --noconfirm --clean --onefile --windowed ^
    --name PowerIT-License-Generator ^
    --distpath dist --workpath build\pyinstaller --specpath build ^
    scripts\ne_license_gui.py || goto :error
echo Built dist\PowerIT-License-Generator.exe
pause
exit /b 0
:error
echo Build failed.
pause
exit /b 1
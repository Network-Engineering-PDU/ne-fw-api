#!/bin/sh
# Build the PowerIT Easy License Generator as one Linux program:
#   dist/PowerIT-License-Generator
# Needs Python 3.8+ with Tkinter (Debian/Ubuntu: apt install python3-tk python3-venv).
set -e
cd "$(dirname "$0")/.."
python3 -m venv build/license-gui-venv
. build/license-gui-venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet "cryptography>=3.4" "pyinstaller>=6.10"
pyinstaller --noconfirm --clean --onefile --windowed \
    --name PowerIT-License-Generator \
    --distpath dist --workpath build/pyinstaller --specpath build \
    scripts/ne_license_gui.py
echo "Built dist/PowerIT-License-Generator"

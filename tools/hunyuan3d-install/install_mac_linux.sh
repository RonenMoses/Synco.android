#!/usr/bin/env bash
# Hunyuan3D-2mini installer (Mac / Linux)
# IMPORTANT: set PYTHON to the python the 3D server uses,
# e.g. PYTHON=/home/me/my3dserver/venv/bin/python
PYTHON="${PYTHON:-python3}"
cd "$(dirname "$0")"
"$PYTHON" install_hunyuan3d.py "$@"

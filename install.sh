#!/bin/sh
set -eu
cd "$(dirname "$0")"
target="${XDG_DATA_HOME:-$HOME/.local/share}"
case "$target" in /*) ;; *) echo 'Use an absolute XDG_DATA_HOME' >&2; exit 1;; esac
/usr/bin/python3 -c "import gi; gi.require_version('Gtk','4.0'); from gi.repository import Gtk"
dir="$target/DriverRadar"
install -Dm755 DriverRadar.py "$dir/DriverRadar.py"
install -Dm644 DriverRadar.svg "$dir/DriverRadar.svg"
install -Dm644 DriverRadar.svg "$target/icons/hicolor/scalable/apps/DriverRadar.svg"
mkdir -p "$target/applications"
/usr/bin/python3 - "$target" <<'PY'
import sys
from pathlib import Path
root=Path(sys.argv[1])
path=str(root/'DriverRadar/DriverRadar.py')
if any(c in path for c in '\n\r"$`\\%'):
    raise ValueError('Unsupported character in installation path')
(root/'applications/io.local.DriverRadar.desktop').write_text(f"""[Desktop Entry]
Type=Application
Name=Driver Radar
Comment=Проверка драйверов видеокарт и микрокода процессора
Exec=/usr/bin/python3 "{path}"
Icon=DriverRadar
Terminal=false
Categories=System;Monitor;
Keywords=NVIDIA;Intel;GPU;CPU;
""")
PY
echo 'Driver Radar установлен в меню приложений.'

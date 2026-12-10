#!/usr/bin/env bash
set -euo pipefail

run_app=false
install_fps=false
install_fps32=false
fps_build_options=(--install)
for option in "$@"; do
    case "$option" in
        --run) run_app=true ;;
        --fps) install_fps=true ;;
        --fps32)
            install_fps=true
            install_fps32=true ;;
        *) printf 'Использование: bash setup_linux.sh [--fps|--fps32] [--run]\n' >&2; exit 2 ;;
    esac
done

if ! command -v apt-get >/dev/null || ! command -v dpkg-query >/dev/null; then
    printf 'Установщик рассчитан на Ubuntu и Debian. Инструкция для других дистрибутивов есть в README.md.\n' >&2
    exit 1
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

# Библиотеки плагина Qt xcb для X11 и XWayland.
packages=(
    python3-venv
    libx11-xcb1 libxkbcommon-x11-0
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1
    libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-sync1 libxcb-xfixes0 libxcb-xkb1
    libgl1 libegl1 libfontconfig1 libdbus-1-3 libatomic1
)
if [[ $install_fps == true ]]; then
    packages+=(g++ libvulkan-dev libxcb-present-dev mesa-utils)
fi
if [[ $install_fps32 == true ]]; then
    if [[ $(uname -m) != x86_64 ]]; then
        printf 'Параметр --fps32 предназначен для Linux x86-64.\n' >&2
        exit 1
    fi
    packages+=(g++-multilib)
    fps_build_options+=(--32-bit)
fi
missing_packages=()
for package in "${packages[@]}"; do
    if [[ $(dpkg-query -W -f='${Status}' "$package" 2>/dev/null) != 'install ok installed' ]]; then
        missing_packages+=("$package")
    fi
done

if (( ${#missing_packages[@]} )); then
    apt=(apt-get)
    if (( EUID != 0 )); then
        apt=(sudo apt-get)
    fi
    "${apt[@]}" update
    "${apt[@]}" install --no-install-recommends "${missing_packages[@]}"
fi

if [[ $install_fps == true ]]; then
    bash build_linux_frames.sh "${fps_build_options[@]}"
fi

if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt

qt_plugins=$(.venv/bin/python -c 'from PySide6.QtCore import QLibraryInfo; print(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))')
if ! dependencies=$(ldd "$qt_plugins/platforms/libqxcb.so" 2>&1); then
    printf 'Не удалось проверить плагин Qt xcb:\n%s\n' "$dependencies" >&2
    exit 1
fi
missing_libraries=$(awk '/=> not found/ { if (!seen[$1]++) print $1 }' <<< "$dependencies")
if [[ -n $missing_libraries ]]; then
    printf 'Плагину Qt xcb не хватает библиотек:\n%s\n' "$missing_libraries" >&2
    exit 1
fi

.venv/bin/python - <<'PYTHON'
import os
import re
import sys
from pathlib import Path


def desktop_arg(value):
    quoted = re.sub(r'(["`$\\])', r'\\\1', str(value))
    return '"' + quoted.replace("\\", "\\\\").replace("%", "%%") + '"'


data = Path(os.environ.get("XDG_DATA_HOME", ""))
if not data.is_absolute():
    data = Path.home() / ".local" / "share"
desktop = data / "applications" / "pcmonitor.desktop"
desktop.parent.mkdir(parents=True, exist_ok=True)
command = " ".join(map(desktop_arg, (sys.executable, Path.cwd() / "main.py")))
desktop.write_text("[Desktop Entry]\nType=Application\nName=PC Мониторинг\n"
                   f"Exec={command}\nTerminal=false\nIcon=utilities-system-monitor\nCategories=System;Monitor;\n",
                   encoding="utf-8")
PYTHON

if [[ $run_app == true ]]; then
    exec .venv/bin/python main.py
fi
printf 'PCMonitor готов к запуску. Откройте «PC Мониторинг» в меню приложений.\n'

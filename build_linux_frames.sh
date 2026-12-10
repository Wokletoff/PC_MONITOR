#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
data_home=${XDG_DATA_HOME:-$HOME/.local/share}
if [[ $data_home != /* ]]; then
    data_home=$HOME/.local/share
fi
manifest=VkLayer_PCMONITOR_frame_capture.json
manifest32=VkLayer_PCMONITOR_frame_capture_i386.json
implicit=$data_home/vulkan/implicit_layer.d
install=false
build32=false
for option in "$@"; do
    case "$option" in
        --install) install=true ;;
        --32-bit) build32=true ;;
        --uninstall)
            rm -f -- "$implicit/$manifest" "$implicit/$manifest32"
            exit 0 ;;
        *)
            printf 'Использование: bash build_linux_frames.sh [--install] [--32-bit] или --uninstall\n' >&2
            exit 2 ;;
    esac
done
if [[ $(getconf LONG_BIT) != 64 ]]; then
    printf 'Для сборки FPS требуется 64-битная Linux-система.\n' >&2
    exit 1
fi
if [[ $build32 == true && $(uname -m) != x86_64 ]]; then
    printf 'Сборка для 32-битных игр i386 требует Linux x86-64.\n' >&2
    exit 1
fi

target=build/pcmonitor-frames
mkdir -p -- "$target"
temp=$(mktemp -d "$target/.build.XXXXXX")
trap 'rm -rf -- "$temp"' EXIT
flags=(-std=c++17 -O2 -Wall -Wextra -fPIC -fvisibility=hidden -shared)
g++ "${flags[@]}" linux_frames/frame_sender.cpp linux_frames/opengl.cpp -ldl -o "$temp/libpcmonitor_gl.so"
g++ "${flags[@]}" linux_frames/frame_sender.cpp linux_frames/vulkan.cpp -pthread -o "$temp/libpcmonitor_vulkan.so"
g++ "${flags[@]}" linux_frames/x11_present.cpp -lxcb -lxcb-present -o "$temp/libpcmonitor_x11.so"
if [[ $build32 == true ]]; then
    mkdir -p -- "$temp/i386"
    g++ -m32 "${flags[@]}" linux_frames/frame_sender.cpp linux_frames/opengl.cpp -ldl -o "$temp/i386/libpcmonitor_gl.so"
    g++ -m32 "${flags[@]}" linux_frames/frame_sender.cpp linux_frames/vulkan.cpp -pthread -o "$temp/i386/libpcmonitor_vulkan.so"
    mkdir -p -- "$target/i386"
    mv -- "$temp"/i386/*.so "$target/i386/"
fi
mv -- "$temp/libpcmonitor_gl.so" "$temp/libpcmonitor_vulkan.so" "$temp/libpcmonitor_x11.so" "$target/"
cp -- "linux_frames/$manifest" "$target/"

if [[ $install == true || $build32 == true ]]; then
    python3 - "$target" "$data_home/pcmonitor/frames" "$implicit" "$manifest" "$manifest32" "$install" "$build32" <<'PYTHON'
import json
import sys
import tempfile
from pathlib import Path

def write(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            staged.close()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


build, directory, implicit = map(Path, sys.argv[1:4])
manifest, manifest32, install, build32 = sys.argv[4:]
library_name = "libpcmonitor_vulkan.so"
if build32 == "true":
    settings = json.loads((build / manifest).read_text(encoding="utf-8"))
    settings["layer"]["library_arch"] = "32"
    settings["layer"]["library_path"] = f"./i386/{library_name}"
    write(build / manifest32, json.dumps(settings, indent=2).encode() + b"\n")

if install == "true":
    for name, subdir in ((manifest, ""), (manifest32, "i386")):
        explicit = build / name
        compiled = build / subdir / library_name
        if not explicit.is_file() or not compiled.is_file():
            continue
        library = directory / subdir / library_name
        settings = json.loads(explicit.read_text(encoding="utf-8"))
        settings["layer"]["library_path"] = str(library)
        settings["layer"]["disable_environment"] = {"PCMONITOR_DISABLE_VULKAN": "1"}
        write(library, compiled.read_bytes())
        write(implicit / name, json.dumps(settings, indent=2).encode() + b"\n")
    print("Автоматический сбор FPS Vulkan включён для текущего пользователя.")
PYTHON
fi

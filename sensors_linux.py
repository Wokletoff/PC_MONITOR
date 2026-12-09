"""Сбор показаний Linux через psutil, sysfs и NVML."""
import os
import platform
import re
import time
from pathlib import Path

import psutil

from sensor_hub import PollingSensorHub
from sensor_nvml import NvmlReader

VENDORS = {"0x1002": "AMD", "0x8086": "Intel", "0x10de": "NVIDIA"}
CPU_HWMON = {"coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "soc_thermal"}
CPU_ZONES = {"x86_pkg_temp", "cpu-thermal", "cpu_thermal", "soc-thermal"}


def read_text(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_number(path):
    if path is not None:
        try:
            return int(read_text(path))
        except ValueError:
            pass
    return None


def first_file(*paths):
    return next((path for path in paths if path.is_file()), None)


def temperature_inputs(hwmon):
    return [(path, read_text(path.with_name(path.name.replace("_input", "_label"))).lower())
            for path in sorted(hwmon.glob("temp*_input"))]


def cpu_sensor_files(sysfs):
    temperatures, powers = [], []
    for directory in sorted((sysfs / "class/hwmon").glob("hwmon*")):
        if read_text(directory / "name") not in CPU_HWMON:
            continue
        inputs = temperature_inputs(directory)
        if inputs:
            for label in ("tdie", "package", "tctl"):
                matches = [path for path, name in inputs if name.startswith(label)]
                if matches:
                    temperatures.extend(matches)
                    break
            else:
                temperatures.extend(path for path, _ in inputs)
        power = first_file(directory / "power1_average", directory / "power1_input")
        if power is not None:
            powers.append(power)
    if not temperatures:
        temperatures = [zone / "temp" for zone in (sysfs / "class/thermal").glob("thermal_zone*")
                        if read_text(zone / "type") in CPU_ZONES]
    return temperatures, powers


def cpu_name(procfs):
    for line in read_text(procfs / "cpuinfo").splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("model name", "Hardware") and value.strip():
            return value.strip()
    return platform.machine()


def active_clock(path):
    if path is not None:
        for line in read_text(path).splitlines():
            if "*" in line:
                match = re.search(r"(\d+)\s*MHz", line, re.I)
                if match:
                    return int(match[1])
    return None


class LinuxGpu:
    def __init__(self, device):
        self.device = device
        vendor = read_text(device / "vendor").lower()
        product = read_text(device / "device").lower()
        self.vendor = VENDORS.get(vendor, "GPU")
        self.name = read_text(device / "product_name") or f"{self.vendor} ({vendor[2:]}:{product[2:]})"
        self.vram_total = read_number(device / "mem_info_vram_total")
        self.load = first_file(device / "gpu_busy_percent")
        self.vram_used = first_file(device / "mem_info_vram_used")
        self.graphics_clock = first_file(device / "pp_dpm_sclk")
        self.memory_clock = first_file(device / "pp_dpm_mclk")
        self.hwmon = {}
        self.boot_gpu = read_number(device / "boot_vga") == 1
        for directory in sorted((device / "hwmon").glob("hwmon*")):
            for path, label in temperature_inputs(directory):
                if label in ("junction", "hotspot"):
                    self.hwmon.setdefault("hotspot", (path, 1000))
                elif label in ("mem", "memory"):
                    self.hwmon.setdefault("mem_temp", (path, 1000))
                elif label in ("edge", "gpu", ""):
                    self.hwmon.setdefault("temp", (path, 1000))
            for key, scale, names in (
                ("power", 1_000_000, ("power1_average", "power1_input")),
                ("fan_rpm", 1, ("fan1_input",)),
                ("voltage", 1000, ("in0_input",)),
            ):
                path = first_file(*(directory / name for name in names))
                if path is not None:
                    self.hwmon.setdefault(key, (path, scale))

    def fast_read(self):
        return {"load": read_number(self.load), "vram_used": read_number(self.vram_used)}

    def slow_read(self):
        values = {"clock": active_clock(self.graphics_clock), "mem_clock": active_clock(self.memory_clock)}
        for key, (path, scale) in self.hwmon.items():
            value = read_number(path)
            if value is not None:
                values[key] = value / scale
        return values


def detect_gpu(sysfs):
    devices = {card.joinpath("device").resolve()
               for card in (sysfs / "class/drm").glob("card*") if re.fullmatch(r"card\d+", card.name)}
    if not devices:
        devices = {device.resolve() for device in (sysfs / "bus/pci/devices").glob("*")
                   if read_text(device / "class").startswith("0x03")}
    gpus = [LinuxGpu(device) for device in sorted(devices) if read_text(device / "vendor")]
    return max(gpus, key=lambda gpu: (bool(gpu.vram_total and gpu.vram_total >= 2 ** 30) or gpu.vendor == "NVIDIA",
                                     gpu.vram_total or 0, gpu.boot_gpu), default=None)


class SensorHub(PollingSensorHub):
    fps_status = "источник кадров для Linux пока не подключён"
    fps_diagnostic = f"FPS: {fps_status}"

    def __init__(self, get_interval_ms, *, sysfs=Path("/sys"), procfs=Path("/proc")):
        super().__init__(get_interval_ms)
        self.cpu_name = cpu_name(procfs)
        self.ram_total = psutil.virtual_memory().total
        self.gpu = detect_gpu(sysfs)
        self.gpu_name = self.gpu.name if self.gpu else None
        self.cpu_temps, self.cpu_powers = cpu_sensor_files(sysfs)
        self.session = os.environ.get("XDG_SESSION_TYPE") or (
            "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11" if os.environ.get("DISPLAY") else "")
        self.nvml_status = None

    def run(self):
        nvml, handle = None, None
        slow_time, self_time = float("-inf"), float("-inf")
        cpu_slow, gpu_slow = {}, {}
        try:
            for generation, resumed in self.polling_cycles():
                try:
                    if resumed:
                        psutil.cpu_percent(None)
                        self._proc.cpu_percent(None)
                        slow_time = self_time = float("-inf")
                    if self.gpu and self.gpu.vendor == "NVIDIA" and self.nvml_status is None:
                        try:
                            nvml = NvmlReader()
                            handle = nvml.nv.nvmlDeviceGetHandleByPciBusId(self.gpu.device.name)
                            self.nvml_status = ("ok", "NVML: видеокарта подключена")
                        except ImportError:
                            self.nvml_status = ("warn", "NVML: установите пакет nvidia-ml-py в окружение PCMonitor")
                        except Exception as e:
                            self.nvml_status = ("warn", f"NVML: {e}. Проверьте драйвер NVIDIA")
                    now = time.monotonic()
                    if now - slow_time >= 1:
                        cpu_slow = self._read_cpu_slow()
                        gpu_slow = self.gpu.slow_read() if self.gpu else {}
                        if handle is not None:
                            gpu_slow.update(nvml.read_device(handle))
                        slow_time = now
                    vm = psutil.virtual_memory()
                    gpu = {} if self.gpu is None else {
                        "name": self.gpu_name, "vram_total": self.gpu.vram_total, **self.gpu.fast_read(), **gpu_slow}
                    snap = {"gpu": gpu, "cpu": {"name": self.cpu_name, "load": psutil.cpu_percent(None), **cpu_slow},
                            "ram": {"used": vm.total - vm.available, "total": vm.total, "load": vm.percent},
                            "fps": {"status": self.fps_status}}
                    self.publish(generation, snapshot=snap)
                    if now - self_time >= 2:
                        self.publish(generation, usage=self._measure_self())
                        self_time = now
                except (OSError, psutil.Error) as e:
                    self.note(f"Сбор данных Linux: {e}")
        finally:
            if nvml is not None:
                try:
                    nvml.nv.nvmlShutdown()
                except nvml.nv.NVMLError:
                    pass

    def _read_cpu_slow(self):
        try:
            frequency = psutil.cpu_freq()
        except (OSError, NotImplementedError):
            frequency = None
        temps = [value for value in map(read_number, self.cpu_temps) if value is not None]
        powers = [value for value in map(read_number, self.cpu_powers) if value is not None]
        return {"clock": frequency.current if frequency and frequency.current > 0 else None,
                "temp": max(temps) / 1000 if temps else None,
                "power": sum(powers) / 1_000_000 if powers else None}

    def diagnostics(self):
        with self._polling:
            snap, usage, notes = self.snapshot, self.usage, tuple(self.notes)
        rows = [("ok", f"Linux · сеанс {self.session}") if self.session else ("ok", "Linux")]
        if snap:
            rows.append(("ok", f"CPU и ОЗУ: данные поступают · {self.cpu_name}"))
        else:
            rows.append(("ok", "CPU и ОЗУ: ожидание данных оверлея"))
        if self.gpu_name:
            rows.append(("ok", f"Видеокарта: {self.gpu_name}"))
            if snap:
                gpu = snap["gpu"]
                for keys, label in ((["load"], "Загрузка GPU"), (["temp"], "Температура GPU"),
                                    (["vram_used", "vram_total"], "Видеопамять")):
                    present = all(gpu.get(key) is not None for key in keys)
                    rows.append(("ok" if present else "warn", f"{label}: " + (
                        "данные поступают" if present else "драйвер не предоставил показания")))
                optional = (("clock", "частота"), ("mem_clock", "частота памяти"), ("power", "мощность"),
                            ("voltage", "напряжение"), ("hotspot", "hotspot"), ("mem_temp", "температура памяти"))
                missing = [label for key, label in optional if gpu.get(key) is None]
                if gpu.get("fan_rpm") is None and gpu.get("fan_pct") is None:
                    missing.append("вентиляторы")
                if missing:
                    rows.append(("info", "Доп. датчики GPU без показаний: " + ", ".join(missing)))
            if self.nvml_status is not None:
                rows.append(self.nvml_status)
        else:
            rows.append(("warn", "Видеокарта: адаптер с доступными данными в sysfs не обнаружен"))
        cpu_temp = snap.get("cpu", {}).get("temp")
        if cpu_temp is not None:
            rows.append(("ok", "Температура CPU: данные поступают"))
        elif not self.cpu_temps:
            rows.append(("warn", "Температура CPU: датчик ядра не найден; для проверки можно использовать lm-sensors"))
        elif snap:
            rows.append(("warn", "Температура CPU: датчик найден, показания не получены"))
        else:
            rows.append(("ok", "Температура CPU: ожидание данных датчика"))
        if snap and snap["cpu"].get("power") is None:
            rows.append(("info", "Мощность CPU: драйвер не предоставил показания через hwmon"))
        rows.append(("info", self.fps_diagnostic))
        if usage:
            rows.append(("ok", f"Нагрузка монитора: CPU {usage['cpu']:.1f} %, RAM {usage['ram'] / 2 ** 20:.0f} МБ"))
        rows.extend(("error", note) for note in notes)
        return rows

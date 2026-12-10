"""Сбор показаний Linux через psutil, sysfs и NVML."""
import errno
import os
import platform
import re
import threading
import time
from pathlib import Path

import psutil

from native_fps import NativeFrames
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
        self.vmware_svga = (vendor, product) == ("0x15ad", "0x0405")
        if self.vmware_svga:
            self.name = "VMware SVGA (15ad:0405) · виртуальный адаптер"
        else:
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
    def __init__(self, get_interval_ms, *, get_frame_config=None, sysfs=Path("/sys"), procfs=Path("/proc"),
                 qt_platform="", xcb_error=""):
        super().__init__(get_interval_ms)
        self.cpu_name = cpu_name(procfs)
        self.ram_total = psutil.virtual_memory().total
        self.gpu = detect_gpu(sysfs)
        self.gpu_name = self.gpu.name if self.gpu else None
        self.cpu_temps, self.cpu_powers = cpu_sensor_files(sysfs)
        self.session = os.environ.get("XDG_SESSION_TYPE") or (
            "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11" if os.environ.get("DISPLAY") else "")
        self.qt_platform = qt_platform
        self.wayland_notice = self._wayland_notice(xcb_error)
        self.nvml_status = None
        self.get_frame_config = get_frame_config
        self.frame_reader = None
        self._frames_lock = threading.Lock()
        self._frames_retry = 0
        self._frames_error = ""
        self._last_fps_source = None
        self.fps_waiting = "ожидание кадров"

    @property
    def fps_diagnostic(self):
        with self._polling:
            status = self.snapshot.get("fps", {}).get("status", self.fps_waiting)
        return f"FPS: {status}"

    def _read_frames(self):
        cfg = self.get_frame_config() if self.get_frame_config is not None else {}
        with self._frames_lock:
            with self._polling:
                if self._stopping or not self._polling_active:
                    return {}
            if not (cfg.get("fps.show") or cfg.get("graph.show")):
                self._close_frame_reader()
                return {"status": "включите FPS или график времени кадра в настройках"}
            now = time.monotonic()
            if self.frame_reader is None and now >= self._frames_retry:
                try:
                    self.frame_reader = NativeFrames(
                        x11=self.qt_platform == "xcb" and self.session in ("x11", "wayland")
                    )
                except OSError as error:
                    self._frames_retry = now + 2
                    self._frames_error = ("приёмник уже занят, проверьте другие экземпляры PCMonitor"
                                          if error.errno == errno.EADDRINUSE else f"ошибка приёмника: {error}")
                build = Path(__file__).resolve().parent / "build" / "pcmonitor-frames"
                if not (build / "libpcmonitor_gl.so").is_file():
                    self.fps_waiting = "соберите модуль кадров через bash setup_linux.sh --fps"
                else:
                    data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
                    if not data_home.is_absolute():
                        data_home = Path.home() / ".local" / "share"
                    implicit = data_home / "vulkan/implicit_layer.d/VkLayer_PCMONITOR_frame_capture.json"
                    if implicit.is_file():
                        self.fps_waiting = ("ожидание кадров Vulkan. Для OpenGL можно запустить игру "
                                            "в разделе «Настройки → FPS»")
                    else:
                        self.fps_waiting = ("запустите игру в разделе «Настройки → FPS». Для автостарта "
                                            "Vulkan установите PCMonitor с параметром --fps")
            if self.frame_reader is None:
                return {"status": self._frames_error}
            fps = cfg.get("fps.show")
            average, low1, low01 = (fps and cfg.get(f"stats.{name}") for name in ("avg", "low1", "low01"))
            stats = cfg["stats.seconds"] if average or low1 or low01 else 0
            graph = cfg["graph.seconds"] if cfg.get("graph.show") else 0
            sample = self.frame_reader.read(stats, graph, self.fps_waiting, average=average, low1=low1, low01=low01)
            if sample.get("source"):
                with self._polling:
                    self._last_fps_source = (sample["source"], sample["process"], time.time())
            return sample

    def _close_frame_reader(self):
        if self.frame_reader is not None:
            self.frame_reader.close()
            self.frame_reader = None

    def set_polling(self, active):
        super().set_polling(active)
        if not active:
            with self._frames_lock:
                self._close_frame_reader()

    def _wayland_notice(self, xcb_error):
        if not self.qt_platform.startswith("wayland"):
            return ""
        if xcb_error:
            return (f"XWayland: Qt не загрузил xcb ({xcb_error}). "
                    "На Ubuntu и Debian запустите bash setup_linux.sh и перезапустите PCMonitor")
        return ("Wayland: расположение и порядок окон задаёт композитор. "
                "Для привязки к углу и показа поверх окон используйте X11 или XWayland")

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
                            "fps": self._read_frames()}
                    self.publish(generation, snapshot=snap)
                    if now - self_time >= 2:
                        self.publish(generation, usage=self._measure_self())
                        self_time = now
                except (OSError, psutil.Error) as e:
                    self.note(f"Сбор данных Linux: {e}")
        finally:
            with self._frames_lock:
                self._close_frame_reader()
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
            last_fps_source = self._last_fps_source
        environment = ["Linux"]
        if self.session:
            environment.append(f"сеанс {self.session}")
        if self.qt_platform:
            backend = "XWayland" if self.qt_platform == "xcb" and self.session == "wayland" else self.qt_platform
            environment.append(f"окна: {backend}")
        rows = [("ok", " · ".join(environment))]
        if self.wayland_notice:
            rows.append(("warn", self.wayland_notice))
        if snap:
            rows.append(("ok", f"CPU и ОЗУ: данные поступают · {self.cpu_name}"))
        else:
            rows.append(("ok", "CPU и ОЗУ: ожидание данных оверлея"))
        virtual_gpu = self.gpu is not None and self.gpu.vmware_svga
        if self.gpu_name:
            rows.append(("ok", f"Видеокарта: {self.gpu_name}"))
            if snap:
                gpu = snap["gpu"]
                for keys, label in ((["load"], "Загрузка GPU"), (["temp"], "Температура GPU"),
                                    (["vram_used", "vram_total"], "Видеопамять")):
                    present = all(gpu.get(key) is not None for key in keys)
                    if present:
                        rows.append(("ok", f"{label}: данные поступают"))
                    elif virtual_gpu:
                        rows.append(("info", f"{label}: виртуальный адаптер не предоставил показания"))
                    else:
                        rows.append(("warn", f"{label}: драйвер не предоставил показания"))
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
        elif not self.cpu_temps and virtual_gpu:
            rows.append(("info", "Температура CPU: гостевая система не предоставила датчик"))
        elif not self.cpu_temps:
            rows.append(("warn", "Температура CPU: датчик ядра не найден; для проверки можно использовать lm-sensors"))
        elif snap:
            rows.append(("warn", "Температура CPU: датчик найден, показания не получены"))
        else:
            rows.append(("ok", "Температура CPU: ожидание данных датчика"))
        if snap and snap["cpu"].get("power") is None:
            rows.append(("info", "Мощность CPU: драйвер не предоставил показания через hwmon"))
        fps_active = snap.get("fps", {}).get("fps") is not None
        rows.append(("ok" if fps_active else "info", self.fps_diagnostic))
        if not fps_active and last_fps_source:
            source, process, timestamp = last_fps_source
            clock = time.strftime("%H:%M:%S", time.localtime(timestamp))
            rows.append(("info", f"Последний источник FPS — {source} · {process} · {clock}"))
        if usage:
            rows.append(("ok", f"Нагрузка монитора: CPU {usage['cpu']:.1f} %, RAM {usage['ram'] / 2 ** 20:.0f} МБ"))
        rows.extend(("error", note) for note in notes)
        return rows

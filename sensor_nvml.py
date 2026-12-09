"""Чтение датчиков NVIDIA через NVML на Windows и Linux."""


class NvmlReader:
    def __init__(self):
        import pynvml as nv
        nv.nvmlInit()
        self.nv = nv
        self.devices = {}
        for i in range(nv.nvmlDeviceGetCount()):
            h = nv.nvmlDeviceGetHandleByIndex(i)
            name = nv.nvmlDeviceGetName(h)
            self.devices[name.decode() if isinstance(name, bytes) else name] = h

    def read(self, name):
        h = self.devices.get(name) or (next(iter(self.devices.values())) if len(self.devices) == 1 else None)
        if h is None:
            return {}
        return self.read_device(h)

    def read_device(self, h):
        nv, out = self.nv, {}
        calls = {
            "load": lambda: nv.nvmlDeviceGetUtilizationRates(h).gpu,
            "temp": lambda: nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU),
            "clock": lambda: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_GRAPHICS),
            "mem_clock": lambda: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_MEM),
            "power": lambda: nv.nvmlDeviceGetPowerUsage(h) / 1000,
            "fan_pct": lambda: nv.nvmlDeviceGetFanSpeed(h),
        }
        for key, fn in calls.items():
            try:
                out[key] = fn()
            except nv.NVMLError:
                pass
        try:
            mem = nv.nvmlDeviceGetMemoryInfo(h)
            out["vram_used"], out["vram_total"] = mem.used, mem.total
        except nv.NVMLError:
            pass
        return out

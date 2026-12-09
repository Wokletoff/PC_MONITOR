"""Список показателей. Отсюда строятся и настройки, и оверлей:
чтобы добавить новый показатель, достаточно одной строки здесь + значения в sensors.py."""

from indication import finite, ratio

GIB = 2 ** 30


def num(key, pattern):
    def get(d):
        v = d.get(key)
        return None if v is None else pattern.format(v)
    return get


def used_total(used_key, total_key):
    def get(d):
        u, t = d.get(used_key), d.get(total_key)
        if u is None or not t:
            return None
        return f"{u / GIB:.1f} / {t / GIB:.0f} ГБ"
    return get


PCT = "{:.0f} %"
TEMP = "{:.0f} °C"
MHZ = "{:.0f} МГц"
WATT = "{:.0f} Вт"

# (ключ, подпись, функция-форматтер, включён по умолчанию)
METRICS = {
    "gpu": [
        ("load", "Загрузка", num("load", PCT), True),
        ("temp", "Температура", num("temp", TEMP), True),
        ("clock", "Частота", num("clock", MHZ), True),
        ("voltage", "Напряжение", num("voltage", "{:.3f} В"), False),
        ("power", "Потребление", num("power", WATT), True),
        ("fan_rpm", "Обороты вент.", num("fan_rpm", "{:.0f} об/мин"), False),
        ("fan_pct", "Обороты вент. в %", num("fan_pct", PCT), False),
        ("hotspot", "Температура Hotspot", num("hotspot", TEMP), False),
        ("mem_temp", "Температура памяти", num("mem_temp", TEMP), False),
        ("mem_clock", "Память GPU", num("mem_clock", MHZ), True),
        ("vram", "Видеопамять", used_total("vram_used", "vram_total"), True),
    ],
    "cpu": [
        ("load", "Загрузка", num("load", PCT), True),
        ("temp", "Температура", num("temp", TEMP), True),
        ("clock", "Частота", num("clock", MHZ), True),
        ("power", "Потребление", num("power", WATT), True),
    ],
    "ram": [
        ("used", "Использовано", used_total("used", "total"), True),
        ("load", "Загрузка", num("load", PCT), True),
        ("speed", "Скорость", num("speed", MHZ), True),
    ],
}

SECTION_TITLES = {"gpu": "Видеокарта", "cpu": "Процессор", "ram": "ОЗУ"}

# Верхние деления шкал отображения и ориентиры для масштаба мини-графиков.
DIAL_LIMITS = {
    "gpu": {"load": 100, "temp": 150, "hotspot": 150, "mem_temp": 150, "clock": 4000,
            "voltage": 2, "power": 600, "fan_rpm": 6000, "fan_pct": 100, "mem_clock": 32000,
            "vram": 100},
    "cpu": {"load": 100, "temp": 150, "clock": 7000, "power": 350},
    "ram": {"used": 100, "load": 100, "speed": 10000},
}


def metric_reading(section, key, data):
    if key == "vram":
        value = ratio(data.get("vram_used"), data.get("vram_total"))
    elif section == "ram" and key == "used":
        value = ratio(data.get("used"), data.get("total"))
    else:
        value = data.get(key)
    return value if finite(value) else None


def dial_reading(section, key, data):
    value = metric_reading(section, key, data)
    limit = DIAL_LIMITS[section][key]
    fraction = max(0, min(1, value / limit)) if value is not None else None
    return fraction, limit

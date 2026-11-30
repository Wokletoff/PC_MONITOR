"""Список показателей. Отсюда строятся и настройки, и оверлей:
чтобы добавить новый показатель, достаточно одной строки здесь + значения в sensors.py."""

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


# Пороги для цветовой подсветки значений в оверлее.
# (id, подпись, единица, [(блок, показатель)], предупреждение, критично, «чем больше — тем хуже»)
ALERT_RULES = [
    ("gpu_temp", "Температура GPU", " °C", [("gpu", "temp")], 75, 85, True),
    ("hotspot", "Hotspot GPU", " °C", [("gpu", "hotspot")], 90, 100, True),
    ("mem_temp", "Темп. памяти GPU", " °C", [("gpu", "mem_temp")], 90, 100, True),
    ("cpu_temp", "Температура CPU", " °C", [("cpu", "temp")], 80, 90, True),
    ("cpu_load", "Загрузка CPU", " %", [("cpu", "load")], 85, 95, True),
    ("vram", "Заполнение VRAM", " %", [("gpu", "vram")], 85, 95, True),
    ("ram", "Заполнение ОЗУ", " %", [("ram", "used"), ("ram", "load")], 85, 95, True),
    ("fps", "FPS ниже", "", [("fps", "fps")], 60, 30, False),
]
ALERT_INDEX = {target: rule for rule in ALERT_RULES for target in rule[3]}


def metric_value(sec, key, d):
    """Числовое значение показателя для сравнения с порогом (заполнение памяти — в %)."""
    if key == "vram":
        u, t = d.get("vram_used"), d.get("vram_total")
        return u / t * 100 if u is not None and t else None
    if sec == "ram" and key == "used":
        u, t = d.get("used"), d.get("total")
        return u / t * 100 if u is not None and t else None
    return d.get(key)
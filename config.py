import json
import sys
from pathlib import Path

from metrics import ALERT_RULES, METRICS

# В собранном exe файлы (config.json, lhm/, PresentMon) лежат рядом с exe, а не рядом с .py
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"

BACKGROUNDS_DIR = APP_DIR / "backgrounds"  # сюда копируются выбранные картинки фона


def background_path(name):
    """Полный путь к картинке фона (или None, если не выбрана или файла нет)."""
    if not name:
        return None
    path = BACKGROUNDS_DIR / name
    return path if path.is_file() else None


POSITIONS = ["Вверху слева", "Вверху справа", "Внизу слева", "Внизу справа"]

DEFAULTS = {
    "general.enabled": True,
    "general.screen": "",          # имя экрана (QScreen.name()); пусто = основной
    "general.position": POSITIONS[0],
    "general.offset_x": 20,
    "general.offset_y": 20,
    "general.interval": 500,

    "ui.theme": "graphite",        # тема окна настроек (themes.py)
    "ui.effects": True,            # анимация сезонных тем в окне настроек
    "look.overlay_effects": True,  # анимация сезонных тем на фоне оверлея
    "look.font_size": 12,
    "look.opacity": 80,
    "look.bg_color": "#0C0C0E",    # цвет фона панели оверлея
    "look.bg_image": "",           # картинка фона: имя файла в папке backgrounds/ (пусто — без картинки)
    "look.bg_dim": 45,             # затемнение картинки цветом фона, %
    "look.width": 220,
    "look.radius": 10,
    "look.vendor_colors": True,    # устарело, оставлено для чтения старых config.json
    "look.palette": "vendor",      # палитра GPU/CPU в оверлее (overlay.PALETTES)
    "look.color_fps": "#FF6A13",
    "look.color_gpu": "#3DDC6B",
    "look.color_cpu": "#4EA8FF",
    "look.color_ram": "#B784FF",
    "look.color_graph": "#E02424",

    "fps.show": True,
    "fps.latency": True,
    "fps.window": True,

    "stats.avg": True,
    "stats.low1": True,
    "stats.low01": True,
    "stats.seconds": 30,

    "graph.show": True,
    "graph.height": 80,
    "graph.seconds": 10,
}
# цветовая подсветка критических значений
DEFAULTS["alerts.enabled"] = True
DEFAULTS["alerts.color_warn"] = "#FFC53D"
DEFAULTS["alerts.color_crit"] = "#FF4D4F"
for _rid, _label, _unit, _targets, _warn, _crit, _higher in ALERT_RULES:
    DEFAULTS[f"alerts.{_rid}.on"] = True
    DEFAULTS[f"alerts.{_rid}.warn"] = _warn
    DEFAULTS[f"alerts.{_rid}.crit"] = _crit

# порядок блоков в оверлее и показателей внутри блоков (меняется перетаскиванием в настройках)
DEFAULTS["layout.blocks"] = ["fps", "gpu", "cpu", "ram", "graph"]
for _section, _items in METRICS.items():
    DEFAULTS[f"{_section}.show"] = True
    DEFAULTS[f"layout.{_section}"] = [m[0] for m in _items]
    for _key, _label, _fmt, _on in _items:
        DEFAULTS[f"{_section}.{_key}"] = _on


def sanitize(data):
    """Берём только известные ключи с правильным типом — защита от битого/чужого файла.
    В списках порядка выкидываем неизвестное и дописываем в конец новые пункты."""
    out = {}
    for k, v in data.items():
        if k not in DEFAULTS or type(v) is not type(DEFAULTS[k]):
            continue
        if isinstance(v, list):
            known = DEFAULTS[k]
            v = list(dict.fromkeys(x for x in v if x in known))
            v += [x for x in known if x not in v]
        out[k] = v
    return out


def load(path=CONFIG_PATH):
    cfg = dict(DEFAULTS)
    try:
        data = sanitize(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return cfg
    if "look.palette" not in data and data.get("look.vendor_colors") is False:
        data["look.palette"] = "custom"  # раньше фирменные цвета были выключены — значит, свои
    cfg.update(data)
    return cfg


def save(cfg, path=CONFIG_PATH):
    Path(path).write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
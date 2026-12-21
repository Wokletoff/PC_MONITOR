"""Отрисовка оверлея. Один и тот же OverlayModel рисует и окно поверх игры,
и предпросмотр в настройках — поэтому они всегда выглядят одинаково."""
import random
import re
import time
from math import ceil
from collections import deque
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen,
                           QGradient, QRadialGradient, QPixmap, QPolygonF)
from PySide6.QtWidgets import QWidget

from config import (COMPACT_OVERLAY_STYLE, DIAGNOSTIC_OVERLAY_STYLE, GAME_OVERLAY_STYLE,
                    SENSOR_WIDGET_STYLE, VERTICAL_PANEL_STYLE, LINES_STYLE, COLUMNS_STYLE, METALLIC_FINISHES,
                    DEEP_INDIGO)
from effects import Animator
from indication import Indicator, finite
from metrics import GIB, METRICS, SECTION_TITLES, metric_reading
from themes import THEMES

PAD = 12
WHITE = QColor("#FFFFFF")
SOFT = QColor("#D8D8D8")
COMPACT_GAP = 7
WIDGET_PADDING = 7
TILE_PADDING = 4
TILE_GAP = 3
HISTORY_SECONDS = 8
TREND_SECONDS = 5
BAR_KEYS = {"load", "vram", "used", "fan_pct"}
TREND_MIN_CHANGE = {"clock": 50, "mem_clock": 50, "speed": 50, "power": 3}
BAR_SEGMENTS = 10
BAR_HEIGHT = 4
BAR_TOP_GAP = 4
PANEL_BAR_HEIGHT = BAR_TOP_GAP + BAR_HEIGHT + 2
COMPACT_SECTIONS = {"gpu": "GPU", "cpu": "CPU", "ram": "ОЗУ"}
GAUGE_SECTIONS = (("gpu", "GPU"), ("cpu", "CPU"), ("ram", "DRAM"))
COMPACT_LABELS = {
    "load": "Загр.", "temp": "Темп.", "clock": "Част.", "voltage": "Напр.", "power": "Мощн.",
    "fan_rpm": "Вент. RPM", "fan_pct": "Вент. %", "hotspot": "Hotspot", "mem_temp": "Пам. °C",
    "mem_clock": "Пам. МГц", "vram": "VRAM", "used": "Занято", "speed": "Скорость",
}
TILE_LABELS = {"load": "Загрузка", "mem_temp": "Темп. VRAM", "mem_clock": "Част. VRAM",
               "fan_rpm": "Обороты", "fan_pct": "Вентилятор", "speed": "Скорость"}


def short_name(name):
    """'AMD Ryzen 7 7800X3D 8-Core Processor' -> 'Ryzen 7 7800X3D', 'NVIDIA GeForce RTX 5060 Ti' -> 'RTX 5060 Ti'."""
    if not name:
        return None
    s = re.sub(r"\((R|TM)\)|NVIDIA|GeForce|AMD|Radeon(?= RX)|Intel|\d+-Core|Processor|CPU|"
               r"with Radeon Graphics|@.*", "", name, flags=re.I)
    return re.sub(r"\s+", " ", s).strip() or name


# Фирменные цвета. У Intel основной синий (#0071C5) почти не виден на тёмном фоне,
# поэтому взят их второй фирменный, Energy Blue.
VENDOR_COLORS = {"NVIDIA": "#76B900", "AMD": "#ED4D1C", "Intel": "#00C7FD"}
# свой цвет процессора; для производителей, которых здесь нет, он вычисляется из цвета видеокарты
VENDOR_CPU_COLORS = {"AMD": "#ED1C24"}


def vendor_of(name):
    n = (name or "").lower()
    if "nvidia" in n or "geforce" in n:
        return "NVIDIA"
    if "amd" in n or "radeon" in n or "ryzen" in n:
        return "AMD"
    if "intel" in n:
        return "Intel"
    return None


# Палитры для блоков «Видеокарта» и «Процессор»: (цвет подписей, цвет значений)
PALETTES = {
    "vendor": {"name": "Фирменные"},       # цвета производителя, определяются по названию железа
    "custom": {"name": "Свои цвета"},      # цвета из пикеров ниже
    "sage": {"name": "Лист и глина", "gpu": ("#A6D9AA", "#EFF8EB"), "cpu": ("#DCA88F", "#FFF1E8")},
    "aurora": {"name": "Сев. сияние", "gpu": ("#5EEAD4", "#F0FDFA"), "cpu": ("#A78BFA", "#F5F3FF")},
    "sunset": {"name": "Закат", "gpu": ("#FB923C", "#FFF7ED"), "cpu": ("#F472B6", "#FDF2F8")},
    "fire_ice": {"name": "Лёд и пламя", "gpu": ("#60A5FA", "#EFF6FF"), "cpu": ("#F87171", "#FEF2F2")},
    "neon": {"name": "Неон", "gpu": ("#00E5FF", "#FFFFFF"), "cpu": ("#FF2E88", "#FFFFFF")},
    "retro": {"name": "Ретро", "gpu": ("#39FF6A", "#E8FFE6"), "cpu": ("#FFB000", "#FFF4D6")},
    "mono": {"name": "Монохром", "gpu": ("#D4D4D4", "#FFFFFF"), "cpu": ("#9CA3AF", "#FFFFFF")},
}


def _vendor_color(sec, name):
    vendor = vendor_of(name)
    if not vendor:
        return None
    c = QColor(VENDOR_COLORS[vendor])
    if sec == "cpu" and vendor in VENDOR_CPU_COLORS:
        return VENDOR_CPU_COLORS[vendor]
    if sec == "cpu":  # процессор — тот же цвет, чуть сдвинутый, чтобы отличался от видеокарты
        h, s, l, a = c.getHslF()
        c = QColor.fromHslF(((h * 360 - 10) % 360) / 360, max(0.0, s - 0.08), min(0.8, l + 0.07), a)
    return c.name()


def section_colors(sec, d, cfg):
    """(цвет подписей, цвет значений) для блока с учётом выбранной палитры."""
    palette = cfg["look.palette"]
    if sec in ("gpu", "cpu"):
        preset = PALETTES.get(palette, {})
        if sec in preset:
            return preset[sec]
        if palette == "vendor":
            c = _vendor_color(sec, d.get("name"))
            if c:
                return c, "#FFFFFF"
    return cfg[f"look.color_{sec}"], "#FFFFFF"


def palette_preview(key, cfg):
    """Цвета для карточки палитры: на примере NVIDIA + AMD."""
    cfg = dict(cfg, **{"look.palette": key})
    return (section_colors("gpu", {"name": "NVIDIA GeForce"}, cfg),
            section_colors("cpu", {"name": "AMD Ryzen"}, cfg))


def metallic_finish(name, opacity=1.0):
    colors = [QColor(code) for code in METALLIC_FINISHES[name]]
    for color in colors:
        color.setAlphaF(opacity)
    shadow, base, shine = colors
    # Рассеянный свет за верхним краем, в долях размера панели.
    gradient = QRadialGradient(.17, -.32, 1.64)
    gradient.setCoordinateMode(QGradient.ObjectBoundingMode)
    gradient.setColorAt(0, shine.darker(135))
    gradient.setColorAt(.32, base.darker(150))
    gradient.setColorAt(.83, shadow)
    gradient.setColorAt(1, shadow)
    return gradient


SOLID_BACKGROUNDS = {DEEP_INDIGO: "#19183D", "Графит": "#151517", "Сланец": "#121B24", "Тёплый серый": "#201C19"}


def overlay_background(name, theme, style, opacity=1.0):
    if name in METALLIC_FINISHES:
        return metallic_finish(name, opacity)
    if name == "В цвет темы":
        tint = QColor(THEMES.get(theme, THEMES["graphite"])["accent"])
        bg = QColor(*(round(15 + channel * .075) for channel in tint.getRgb()[:3]))
    elif name in SOLID_BACKGROUNDS:
        bg = QColor(SOLID_BACKGROUNDS[name])
    elif style in (DIAGNOSTIC_OVERLAY_STYLE, GAME_OVERLAY_STYLE, SENSOR_WIDGET_STYLE):
        bg = QColor("#171717")
    elif style in (COMPACT_OVERLAY_STYLE, VERTICAL_PANEL_STYLE):
        bg = QColor(14, 15, 19)
    else:
        bg = QColor(12, 12, 14)
    bg.setAlphaF(opacity)
    return bg


def overlay_effect(cfg):
    """Снег/искры на фоне оверлея, если выбрана сезонная тема и анимация не выключена."""
    if not cfg.get("look.overlay_effects", True):
        return None
    return THEMES.get(cfg.get("ui.theme"), {}).get("effect")


def make_overlay_animator(on_frame):
    # в оверлее частицы мельче и прозрачнее, чтобы не мешать читать цифры; 24 кадра/с достаточно
    return Animator(on_frame, fps=24, size_scale=0.85, opacity=0.8, rate_scale=1.8)


def _font(px, bold=False):
    f = QFont("Segoe UI")
    f.setPixelSize(px)
    f.setBold(bold)
    return f


_FONTS = {}


def _fonts(size):
    """Шрифты и их метрики создаются один раз на размер, а не на каждом обновлении."""
    if size not in _FONTS:
        f = {"big": _font(round(size * 1.75), True), "head": _font(round(size * 1.15), True),
             "body": _font(size), "val": _font(size, True), "small": _font(max(8, size - 1)),
             "small_bold": _font(max(8, size - 1), True)}
        _FONTS[size] = (f, {k: QFontMetrics(v) for k, v in f.items()})
    return _FONTS[size]


def _n(v, pattern="{:.0f}"):
    return "—" if v is None else pattern.format(v)


def overlay_screen(cfg):
    return next((screen for screen in QGuiApplication.screens() if screen.name() == cfg["general.screen"]),
                None) or QGuiApplication.primaryScreen()


@dataclass
class PanelSection:
    label: str
    color: str
    headline: list
    details: list
    bar: Optional[tuple]
    width: int


@dataclass
class SensorWidgetSection:
    title: str
    color: str
    load: Optional[tuple]
    temperature: Optional[tuple]
    lines: list


class SensorHistory:
    def __init__(self):
        self.series = {}

    def clear(self):
        self.series.clear()

    def sample(self, section, key, now, value):
        name = (section, key)
        if name not in self.series:
            self.series[name] = deque(maxlen=HISTORY_SECONDS + 1)
        samples = self.series[name]
        while samples and now - samples[0][0] > HISTORY_SECONDS:
            samples.popleft()
        if not samples or int(now) > int(samples[-1][0]):
            samples.append((now, value))
        return samples


class OverlayModel:
    def __init__(self, snap, cfg, indicator=None, history=None, demo=False, screen=None):
        self.snap, self.cfg = snap, cfg
        self.f, self.m = _fonts(cfg["look.font_size"])
        self.game_bench = cfg.get("look.style") == GAME_OVERLAY_STYLE
        self.compact = cfg.get("look.style") == COMPACT_OVERLAY_STYLE
        self.vertical_panel = cfg.get("look.style") == VERTICAL_PANEL_STYLE
        self.diagnostic = cfg.get("look.style") == DIAGNOSTIC_OVERLAY_STYLE
        self.sensor_widget = cfg.get("look.style") == SENSOR_WIDGET_STYLE
        self.columns = cfg.get("look.style") == COLUMNS_STYLE
        self.flow = self.columns or cfg.get("look.style") == LINES_STYLE
        self.padding = 10 if self.diagnostic or self.game_bench else 5 if self.compact else 8 if self.vertical_panel else PAD
        if self.flow:
            self.padding = 9
            self.flow_width = max(cfg["look.width"] - 2 * self.padding, 16 * cfg["look.font_size"])
        if self.sensor_widget:
            self.padding = 9
            self.sensor_widget_width = cfg["look.width"] - 2 * self.padding
            self.sensor_widget_line = max(self.m["small"].height(), self.m["small_bold"].height()) + 3
            self.sensor_widget_graph = max(16, round(cfg["graph.height"] * .3))
        if self.game_bench:
            legend_width = self.m["small_bold"].horizontalAdvance("100 %") + 8
            self.bench_width = max(cfg["look.width"] - 2 * self.padding, 3 * legend_width)
            scale = cfg["look.dial_size"] / 100
            self.gauge_diameter = min(self.bench_width, round(184 * scale))
            self.bench_graph_height = max(18, round(cfg["graph.height"] / 3))
        if self.diagnostic:
            self.diagnostic_width = max(cfg["look.width"], 25 * cfg["look.font_size"]) - 2 * self.padding
            self.diagnostic_label_width = self.m["val"].horizontalAdvance("DRAM") + 12
        if self.vertical_panel:
            screen = screen or overlay_screen(cfg)
            available = screen.geometry().width() - cfg["general.offset_x"] - 1 if screen else 800
            self.panel_width_limit = max(120, available) - 2 * self.padding
            self.panel_min_width = max(cfg["look.width"] - 2 * self.padding, cfg["look.font_size"] * 10 + 12)
            self.panel_graph_height = max(18, round(cfg["graph.height"] / 3))
            self.panel_detail_height = max(self.m["small"].height(), self.m["small_bold"].height())
        if self.compact:
            self.compact_line_height = self.m["small"].height() + 1
            self.compact_wrap_width = cfg["look.width"] - 2 * (self.padding + WIDGET_PADDING)
            self.widget_fill = QColor(245, 247, 255, round(29 * cfg["look.opacity"] / 100))
            self.card_columns = max(1, min(3, (cfg["look.width"] - 2 * self.padding + TILE_GAP)
                                           // (max(58, cfg["look.font_size"] * 5) + TILE_GAP)))
            self.tile_graph_height = max(16, round(cfg["graph.height"] / 4))
            self.history, self.demo = history, demo
            self.now = time.monotonic()
        elif history is not None:
            history.clear()
        self.indicator = indicator or Indicator()
        self.indicator.begin(cfg)
        self.rows = self._compose()
        self.indicator.end()
        min_width = cfg["look.width"]
        if self.vertical_panel:
            min_width = min(min_width, self.panel_width_limit + 2 * self.padding)
        self.width = max(min_width, max((self._row_w(r) for r in self.rows), default=0) + 2 * self.padding)
        self.height = sum(self._row_h(r) for r in self.rows) + 2 * self.padding

    # ---------- что показываем ----------
    def _compose(self):
        """Блоки и показатели идут в порядке, заданном перетаскиванием в настройках."""
        if self.diagnostic:
            return self._diagnostic_rows()
        if self.sensor_widget:
            return self._sensor_widget_rows()
        if self.game_bench:
            return self._game_bench_rows()
        if self.vertical_panel:
            return self._panel_rows()
        rows = []
        for block in self.cfg["layout.blocks"]:
            if block == "fps":
                self._fps_block(rows)
            elif block == "graph":
                if self.cfg["graph.show"]:
                    if not self.compact:
                        rows.append(("graph",))
                    elif not self.cfg["fps.show"]:
                        self._compact_fps(rows, WHITE, [], "", "")
            else:
                self._section(block, rows)
        return rows

    def _sensor_widget_rows(self):
        cfg, fps = self.cfg, self.snap.get("fps") or {}
        rows = []
        if cfg["fps.show"]:
            latency = f"{fps['latency']:.1f} мс" if finite(fps.get("latency")) else "—"
            rows.append(("sensor_widget_fps", f"{_n(fps.get('fps'))} FPS",
                         latency if cfg["fps.latency"] else "",
                         f"1% low · {_n(fps.get('low1'))}" if cfg["stats.low1"] else ""))
        if cfg["graph.show"]:
            samples = [value for value in fps.get("frametimes", ()) or () if finite(value) and value >= 0]
            rows.append(("sensor_widget_graph", samples))

        sections = {}
        for block, title in GAUGE_SECTIONS:
            if not cfg[f"{block}.show"]:
                continue
            data = self.snap.get(block) or {}
            color, _ = section_colors(block, data, cfg)
            formats = {key: (label, formatter) for key, label, formatter, _ in METRICS[block]}
            load = temperature = None
            lines, pending = [], []
            for key in cfg[f"layout.{block}"]:
                if not cfg[f"{block}.{key}"]:
                    continue
                name, formatter = formats[key]
                reading = metric_reading(block, key, data)
                value = formatter(data) if reading is not None else "—"
                status = self.indicator.color(block, key, data, WHITE)
                if key == "load":
                    load = (value, status, reading)
                elif block == "gpu" and key == "temp":
                    temperature = (value, status)
                else:
                    label = COMPACT_LABELS.get(key, name)
                    if block == "gpu":
                        label = {"clock": "Ядро", "fan_rpm": "Вент.", "fan_pct": "Вент.",
                                 "mem_temp": "Память", "mem_clock": "Пам."}.get(key, label)
                        value = value.replace(" об/мин", " RPM") if key == "fan_rpm" else value
                    elif block == "ram":
                        label = "" if key == "used" else "Част." if key == "speed" else label
                    item = (label, value, status)
                    if block != "gpu" or key == "vram":
                        if pending:
                            lines.append(pending)
                            pending = []
                        lines.append([item])
                    else:
                        pending.append(item)
                        if len(pending) == 2:
                            lines.append(pending)
                            pending = []
            if pending:
                lines.append(pending)
            if lines or load or temperature:
                sections[block] = SensorWidgetSection(title, color, load, temperature, lines)

        lower = [sections[block] for block in cfg["layout.blocks"] if block in sections and block != "gpu"]
        for block in cfg["layout.blocks"]:
            if block not in sections:
                continue
            if block == "gpu":
                rows.append(("sensor_widget_hardware", [sections[block]]))
            elif lower:
                rows.append(("sensor_widget_hardware", lower))
                lower = []
        return rows

    def _game_bench_rows(self):
        cfg, fps = self.cfg, self.snap.get("fps") or {}
        channels, sections = [], {}
        for index, (block, title) in enumerate(GAUGE_SECTIONS):
            if not cfg[f"{block}.show"]:
                continue
            data = self.snap.get(block) or {}
            color, _ = section_colors(block, data, cfg)
            if cfg[f"{block}.load"]:
                reading = metric_reading(block, "load", data)
                status = self.indicator.color(block, "load", data, WHITE)
                channels.append((index, title, color, reading, status))

            formats = {key: (label, formatter) for key, label, formatter, _ in METRICS[block]}
            fields = []
            for key in cfg[f"layout.{block}"]:
                if key == "load" or not cfg[f"{block}.{key}"]:
                    continue
                label, formatter = formats[key]
                reading = metric_reading(block, key, data)
                value = formatter(data) if reading is not None else "—"
                status = self.indicator.color(block, key, data, WHITE)
                fields.append((COMPACT_LABELS.get(key, label), value, status))
            if fields:
                lines = self._pack_panel_fields(fields, self.m["small_bold"], self.m["small"], self.bench_width, color)
                sections[block] = ("bench_fields", title, color, lines)

        rows = []
        if channels or cfg["fps.show"]:
            rows.append(("bench_gauge", channels, _n(fps.get("fps")) if cfg["fps.show"] else ""))
        if cfg["fps.show"]:
            stats = []
            if cfg["fps.latency"]:
                latency = f"{fps['latency']:.1f} мс" if finite(fps.get("latency")) else "—"
                stats.append(latency)
            for key, label in (("low1", "1% low"), ("avg", "AVG"), ("low01", "0.1% low")):
                if cfg[f"stats.{key}"]:
                    stats.append(f"{label} {_n(fps.get(key))}")
            if cfg["fps.window"]:
                stats.append(fps.get("process") or "—")
            if stats:
                fields = [("", text, SOFT) for text in stats]
                lines = self._pack_panel_fields(fields, self.m["small"], self.m["small"], self.bench_width, SOFT)
                rows.append(("bench_fields", "", SOFT, lines))
        if cfg["graph.show"]:
            sections["graph"] = ("bench_graph",)
        rows.extend(sections[block] for block in cfg["layout.blocks"] if block in sections)
        return rows

    def _diagnostic_rows(self):
        cfg, fps = self.cfg, self.snap.get("fps") or {}
        blocks = {}
        if cfg["graph.show"]:
            samples = [value for value in fps.get("frametimes", ()) or () if finite(value) and value >= 0]
            scale = max(30, ceil(max(samples, default=0) / 10) * 10)
            blocks["graph"] = ("diagnostic_graph", samples, scale)
        if cfg["fps.show"]:
            latency = f"{fps['latency']:.1f} мс" if finite(fps.get("latency")) else "—"
            blocks["fps"] = ("diagnostic_fps", f"{_n(fps.get('fps'))} FPS",
                             latency if cfg["fps.latency"] else "",
                             f"1% low {_n(fps.get('low1'))}" if cfg["stats.low1"] else "")

        hardware = {}
        font = self.m["val"]
        for block, title in GAUGE_SECTIONS:
            if not cfg[f"{block}.show"]:
                continue
            first, last = ("used", "load") if block == "ram" else ("load", "temp")
            data = self.snap.get(block) or {}
            formats = {key: formatter for key, _, formatter, _ in METRICS[block]}
            middle = [key for key in cfg[f"layout.{block}"] if key not in (first, last)] if block != "ram" else []
            values = {}
            for key in (first, *middle, last):
                if cfg[f"{block}.{key}"] and metric_reading(block, key, data) is not None:
                    values[key] = formats[key](data)
            trailing = values.get(last, "—" if cfg[f"{block}.{last}"] else "")
            fields = []
            if cfg[f"{block}.{first}"]:
                fields.append(("", values.get(first, "—"), self.indicator.color(block, first, data, WHITE)))
            fields.extend(("", values[key], self.indicator.color(block, key, data, WHITE))
                          for key in middle if values.get(key))
            if not fields and not trailing:
                continue
            color, _ = section_colors(block, data, cfg)
            status = self.indicator.color(block, last, data, WHITE) if trailing else WHITE
            hardware[block] = (title, color, trailing, status, fields)
        if hardware:
            trailing_width = max(font.horizontalAdvance(text) for text in
                                 ("100 °C", *(entry[2] for entry in hardware.values()))) + 8
            reserved = self.diagnostic_label_width + trailing_width
            longest_value = max((font.horizontalAdvance(text) for _, _, _, _, fields in hardware.values()
                                 for _, text, _ in fields), default=0)
            self.diagnostic_width = max(self.diagnostic_width, reserved + longest_value)
            for block, (title, color, trailing, status, fields) in hardware.items():
                lines = self._pack_panel_fields(fields, font, font, self.diagnostic_width - reserved, color)
                blocks[block] = ("diagnostic_hardware", title, color, trailing, trailing_width, lines, status)

        rows = []
        for block in cfg["layout.blocks"]:
            if block not in blocks:
                continue
            row = blocks[block]
            if rows and row[0] != rows[-1][0] and "diagnostic_hardware" in (row[0], rows[-1][0]):
                rows.append(("sep",))
            rows.append(row)
        return rows

    def _panel_rows(self):
        rows = []
        for block in self.cfg["layout.blocks"]:
            if not self.cfg[f"{block}.show"]:
                continue
            row = ("graph",)
            if block != "graph":
                section = self._panel_section(block)
                if section is None:
                    continue
                row = ("panel", section)
            if rows:
                rows.append(("sep",))
            rows.append(row)
        return rows

    def _panel_section(self, block):
        cfg, data = self.cfg, self.snap.get(block) or {}
        bar = None
        if block == "fps":
            label, color = "FPS", WHITE.name()
            fps = data.get("fps")
            headline = [("", _n(fps), cfg["look.color_fps"] if fps is not None else WHITE)]
            details = [(name, _n(data.get(key)), SOFT)
                       for key, name in (("avg", "AVG"), ("low1", "1% Low"), ("low01", "0.1% Low"))
                       if cfg[f"stats.{key}"]]
            if cfg["fps.latency"]:
                details.append(("Latency", f"{_n(data.get('latency'), '{:.1f}')} мс", SOFT))
            if cfg["fps.window"]:
                details.append(("Окно:", data.get("process") or "—", SOFT))
        else:
            label = COMPACT_SECTIONS[block]
            color, normal = section_colors(block, data, cfg)
            by_key = {item[0]: item for item in METRICS[block]}
            enabled = [key for key in cfg[f"layout.{block}"] if key in by_key and cfg[f"{block}.{key}"]]
            if not enabled:
                return None
            bar_key = "used" if block == "ram" and "used" in enabled else "load"
            headline_keys = (bar_key,) if block == "ram" else ("load", "temp")
            primary = [key for key in enabled if key in headline_keys] or enabled[:1]
            headline, details = [], []
            for key in enabled:
                _, name, format_value, _ = by_key[key]
                reading = metric_reading(block, key, data)
                value = (format_value(data) or "—") if reading is not None else "—"
                status = self.indicator.color(block, key, data, normal)
                name = COMPACT_LABELS.get(key, name)
                if key in primary:
                    headline.append(("" if key in headline_keys else name, value, status))
                else:
                    details.append((name, value, status))
                if key == bar_key:
                    fraction = max(0, min(1, reading / 100)) if reading is not None else 0
                    bar = (fraction, status if status != normal else None)

        head_font = self.m["head"]
        headline_width = sum(head_font.horizontalAdvance(text) + (head_font.horizontalAdvance(name + " ") if name else 0)
                             for name, text, _ in headline)
        headline_width += COMPACT_GAP * (len(headline) - 1)
        width = min(self.panel_width_limit, max(self.panel_min_width, headline_width + 12))
        headline_lines = self._pack_panel_fields(headline, head_font, head_font, width - 12, color)
        detail_lines = self._pack_panel_fields(details, self.m["small"], self.m["small_bold"], width - 12, color)
        return PanelSection(label, color, headline_lines, detail_lines, bar, width)

    @staticmethod
    def _pack_panel_fields(fields, font, label_font, limit, label_color):
        lines, line, used = [], [], 0
        space = font.horizontalAdvance(" ")
        for label, text, text_color in fields:
            label_width = 0
            if label:
                room = max(limit // 3, limit - font.horizontalAdvance(text)) - space
                label = label_font.elidedText(label, Qt.ElideRight, room)
                label_width = label_font.horizontalAdvance(label) + space if label else 0
            text = font.elidedText(text, Qt.ElideRight, limit - label_width)
            length = label_width + font.horizontalAdvance(text)
            if line and used + COMPACT_GAP + length > limit:
                lines.append(line)
                line, used = [], 0
            if line:
                used += COMPACT_GAP
            if label:
                line.append((label, label_color, used, True))
            line.append((text, text_color, used + label_width, False))
            used += length
        if line:
            lines.append(line)
        return lines

    def _fps_block(self, rows):
        cfg, fps = self.cfg, self.snap.get("fps") or {}
        if not cfg["fps.show"]:
            return
        stats = [(label, key) for label, key in (("AVG", "avg"), ("1% Low", "low1"),
                                                ("0.1% Low", "low01")) if cfg[f"stats.{key}"]]
        value = fps.get("fps")
        color = cfg["look.color_fps"] if value is not None else WHITE
        latency = f"{_n(fps.get('latency'), '{:.1f}')} мс"
        if self.flow:
            if rows:
                rows.append(("sep",))
            rows.append(("title", f"{_n(value)} FPS", latency if cfg["fps.latency"] else "", color))
            line = ""
            for label, key in stats:
                item = f"{label} {_n(fps.get(key))}"
                candidate = f"{line}    {item}" if line else item
                if line and self.m["small"].horizontalAdvance(candidate) > self.flow_width:
                    rows.append(("small", line))
                    line = item
                else:
                    line = candidate
            if line:
                rows.append(("small", line))
            if cfg["fps.window"]:
                rows.append(("small", self.m["small"].elidedText(fps.get("process") or "—", Qt.ElideMiddle, self.flow_width)))
            return
        if self.compact:
            items = [f"{label} {_n(fps.get(key))}" for label, key in stats]
            if cfg["fps.window"]:
                process = f"Окно: {fps.get('process') or '—'}"
                body = self.m["small"]
                width = max(body.horizontalAdvance("Окно: …"), self.compact_wrap_width)
                process = body.elidedText(process, Qt.ElideRight, width)
                items.append(process)
            self._compact_fps(rows, color, items, f"{_n(value)} FPS", latency if cfg["fps.latency"] else "")
            return
        if rows:
            rows.append(("sep",))
        rows.append(("title", "FPS", _n(value), color))
        if stats:
            rows.append(("small", "   ".join(f"{label}: {_n(fps.get(key))}" for label, key in stats)))
        if cfg["fps.latency"]:
            rows.append(("small", f"Latency: {latency}"))
        if cfg["fps.window"]:
            rows.append(("small", f"Окно: {fps.get('process') or '—'}"))

    def _section(self, sec, rows):
        cfg = self.cfg
        if not cfg[f"{sec}.show"]:
            return
        d = self.snap.get(sec) or {}
        color, value_color = section_colors(sec, d, cfg)
        if not self.compact and not self.flow:
            if rows:
                rows.append(("sep",))
            title = "ОЗУ" if sec == "ram" else short_name(d.get("name")) or SECTION_TITLES[sec]
            rows.append(("head", title, color))
        by_key = {m[0]: m for m in METRICS[sec]}
        cards = []
        for key in cfg[f"layout.{sec}"]:
            m = by_key.get(key)
            if m and cfg[f"{sec}.{key}"]:
                value = m[2](d) or "—"
                status_color = self.indicator.color(sec, key, d, value_color)
                if self.flow:
                    label = COMPACT_LABELS.get(key, m[1])
                    if key == "fan_rpm":
                        label = "Обороты"
                    if metric_reading(sec, key, d) is None:
                        value = "—"
                    cards.append((label, value, status_color))
                    continue
                if self.compact:
                    label = TILE_LABELS.get(key, COMPACT_LABELS.get(key, m[1]))
                    if sec == "gpu" and key == "clock":
                        label = "Ядро"
                    if key == "fan_rpm":
                        value = value.replace(" об/мин", " RPM")
                    reading = metric_reading(sec, key, d)
                    highlight = status_color if status_color != value_color else None
                    bar, marker = None, ""
                    if key in BAR_KEYS and reading is not None:
                        bar = max(0, min(1, reading / 100))
                    elif key in TREND_MIN_CHANGE:
                        marker = self._trend_arrow(sec, key, reading)
                    span = self.card_columns if key == "speed" else 2 if key in ("used", "vram") or (
                        sec == "cpu" and self.card_columns == 3 and len(cards) % 2) else 1
                    cards.append((min(self.card_columns, span), label, value if reading is not None else "—",
                                  status_color, highlight, bar, marker, color))
                    continue
                rows.append(("kv", m[1], value, color, status_color))
        if cards and self.flow:
            if rows:
                rows.append(("sep",))
            rows.append(self._flow_section(COMPACT_SECTIONS[sec], color, cards))
            return
        if cards:
            rows.append(("tile_heading", "DRAM" if sec == "ram" else COMPACT_SECTIONS[sec], color))
            line, used = [], 0
            for card in cards:
                if used + card[0] > self.card_columns:
                    rows.append(("cards", line))
                    line, used = [], 0
                line.append(card)
                used += card[0]
            if line:
                rows.append(("cards", line))

    def _flow_section(self, title, color, fields):
        label, value = self.m["small"], self.m["val"]
        if self.columns:
            cell = max(max(label.horizontalAdvance(name), value.horizontalAdvance(text))
                       for name, text, _ in fields)
            width = max(self.flow_width, label.height() + 24 + 2 * cell)
            lines = [fields[i:i + 2] for i in range(0, len(fields), 2)]
            height = len(lines) * (label.height() + value.height() + 4)
            height = max(height, self.m["small_bold"].horizontalAdvance(title) + 8)
        else:
            widest = max(label.horizontalAdvance(name) + value.horizontalAdvance(" " + text)
                         for name, text, _ in fields)
            width = max(self.flow_width, widest + 12)
            lines = self._pack_panel_fields(fields, value, label, width - 10, color)
            height = label.height() + 3 + len(lines) * (value.height() + 3)
        return ("flow", title, color, lines, width, height)

    def _trend_arrow(self, section, key, reading):
        if self.demo:
            return {"clock": "↑", "power": "↓"}.get(key, "") if reading is not None else ""
        if self.history is None:
            return ""
        samples = self.history.sample(section, key, self.now, reading)
        if reading is None:
            return ""
        recent = self.now
        for timestamp, previous in reversed(samples):
            if previous is None or recent - timestamp > 3.2:
                break
            if self.now - timestamp >= TREND_SECONDS:
                delta = reading - previous
                threshold = max(TREND_MIN_CHANGE[key], abs(previous) * 0.03)
                if abs(delta) >= threshold:
                    return "↑" if delta > 0 else "↓"
                break
            recent = timestamp
        return ""

    def _compact_fps(self, rows, color, items, hero, latency):
        graph = None
        small = self.m["small"]
        widest = self.m["big"].horizontalAdvance(hero) + self.m["small_bold"].horizontalAdvance(latency) + COMPACT_GAP
        if self.cfg["graph.show"]:
            fps = self.snap.get("fps") or {}
            graph = [value for value in fps.get("frametimes", ()) or () if finite(value) and value >= 0]
            if not hero:
                items.append("Время кадра")
            items.append(f"{graph[-1]:.1f} мс" if graph else "—")
        lines = []
        line, width = [], 0
        for text in items:
            item_width = small.horizontalAdvance(text)
            if line and width + COMPACT_GAP + item_width > self.compact_wrap_width:
                lines.append(line)
                widest = max(widest, width)
                line, width = [], 0
            if line:
                width += COMPACT_GAP
            line.append((text, width))
            width += item_width
        if line:
            lines.append(line)
            widest = max(widest, width)
        rows.append(("compact", color, lines, widest, hero, latency, graph))

    # ---------- размеры ----------
    def _row_h(self, r):
        k = r[0]
        if k == "flow":
            return r[5]
        if k == "sensor_widget_fps":
            count = bool(r[2]) + bool(r[3])
            return max(self.m["big"].height(), count * self.m["small_bold"].height()) + 2
        if k == "sensor_widget_graph":
            return self.sensor_widget_graph + self.m["small"].height() + 4
        if k == "sensor_widget_hardware":
            return 7 + self.m["val"].height() + max(
                (6 if section.load else 0) + len(section.lines) * self.sensor_widget_line for section in r[1])
        if k == "bench_gauge":
            if r[1]:
                return self.gauge_diameter // 2 + 2 * self.m["small_bold"].height() + 8
            return self.m["big"].height() + self.m["small"].height() + 4
        if k == "bench_fields":
            height = len(r[3]) * (self.m["small_bold"].height() + 1)
            return height + (self.m["small_bold"].height() + 8 if r[1] else 4)
        if k == "bench_graph":
            return self.bench_graph_height + 6
        if k == "diagnostic_graph":
            tick_height = self.m["small"].height()
            return self.cfg["graph.height"] + self.m["val"].height() + 2 * tick_height + 4
        if k == "diagnostic_fps":
            return self.m["val"].height() + 4
        if k == "diagnostic_hardware":
            return max(1, len(r[5])) * (self.m["val"].height() + 2) + 2
        if k == "title":
            return self.m["big"].height()
        if k == "small":
            return self.m["small"].height()
        if k == "head":
            return self.m["head"].height() + 2
        if k == "kv":
            return self.m["body"].height()
        if k == "compact":
            hero_height = self.m["big"].height() + 2 if r[4] else 0
            graph_height = self.tile_graph_height + 3 if r[6] is not None else 0
            return 2 * WIDGET_PADDING + TILE_GAP + hero_height + graph_height + len(r[2]) * self.compact_line_height
        if k == "tile_heading":
            return self.m["small_bold"].height() + 5
        if k == "cards":
            bar_height = 4 if any(card[5] is not None for card in r[1]) else 0
            return 2 * TILE_PADDING + TILE_GAP + self.m["small"].height() + self.m["small_bold"].height() + bar_height
        if k == "panel":
            section = r[1]
            bar_height = PANEL_BAR_HEIGHT if section.bar is not None else 0
            return (self.m["small"].height() + 2 + len(section.headline) * self.m["head"].height()
                    + bar_height + len(section.details) * self.panel_detail_height)
        if k == "sep":
            return 11
        if self.vertical_panel:
            return self.panel_graph_height + 4
        return self.cfg["graph.height"] + 8  # graph

    def _row_w(self, r):
        k = r[0]
        if k == "flow":
            return r[4]
        if k == "sensor_widget_fps":
            details = max(self.m["small_bold"].horizontalAdvance(r[2]), self.m["small"].horizontalAdvance(r[3]))
            return self.m["big"].horizontalAdvance(r[1]) + details + 8
        if k == "sensor_widget_graph":
            font = self.m["small"]
            left = font.horizontalAdvance(f"Время кадра · {self.cfg['graph.seconds']} с")
            right = font.horizontalAdvance(f"{r[1][-1]:.1f} мс" if r[1] else "—")
            return max(self.sensor_widget_width, left + right + 8)
        if k == "sensor_widget_hardware":
            widths = [self._sensor_widget_section_width(section) for section in r[1]]
            return max(self.sensor_widget_width, len(widths) * max(widths) + 8 * (len(widths) - 1))
        if k in ("bench_gauge", "bench_fields", "bench_graph"):
            return self.bench_width
        if k == "diagnostic_fps":
            font = self.m["val"]
            sides = max(font.horizontalAdvance(r[1]), font.horizontalAdvance(r[3]))
            return max(self.diagnostic_width, 2 * (sides + 8) + font.horizontalAdvance(r[2]))
        if k in ("diagnostic_graph", "diagnostic_hardware"):
            return self.diagnostic_width
        if k == "title":
            if self.flow:
                return self.m["big"].horizontalAdvance(r[1]) + 12 + self.m["val"].horizontalAdvance(r[2])
            return self.m["big"].horizontalAdvance(r[1]) + 30 + self.m["big"].horizontalAdvance(r[2])
        if k == "small":
            return self.m["small"].horizontalAdvance(r[1])
        if k == "head":
            return self.m["head"].horizontalAdvance(r[1])
        if k == "kv":
            return self.m["body"].horizontalAdvance(r[1]) + 24 + self.m["val"].horizontalAdvance(r[2])
        if k == "compact":
            return r[3] + 2 * WIDGET_PADDING
        if k == "cards":
            small = self.m["small"]
            column_width = 0
            for span, label, value, _, _, _, marker, _ in r[1]:
                label_width = small.horizontalAdvance(label) + (small.horizontalAdvance(marker) + 3 if marker else 0)
                content_width = max(label_width, self.m["small_bold"].horizontalAdvance(value))
                column_width = max(column_width, ceil((content_width + 2 * TILE_PADDING + TILE_GAP) / span))
            return self.card_columns * column_width - TILE_GAP
        if k == "panel":
            return r[1].width
        return 0

    def _sensor_widget_section_width(self, section):
        font, small = self.m["val"], self.m["small"]
        label_width = font.horizontalAdvance(section.title)
        load_width = font.horizontalAdvance(section.load[0]) if section.load else 0
        temp_width = font.horizontalAdvance(section.temperature[0]) if section.temperature else 0
        widest = (2 * max(label_width, temp_width) + load_width + 8 if load_width and temp_width
                  else label_width + load_width + temp_width + 6)
        for line in section.lines:
            widths = [self.m["small_bold"].horizontalAdvance(value)
                      + (small.horizontalAdvance(label) + 4 if label else 0) for label, value, _ in line]
            widest = max(widest, len(widths) * max(widths) + 7 * (len(widths) - 1))
        return widest

    # ---------- отрисовка ----------
    def paint(self, p: QPainter, particles=None):
        """Фон → частицы → текст. Если есть анимация, текст рисуется один раз в картинку
        (кэш живёт, пока не пришли новые данные), а на каждом кадре только копируется —
        так кадр анимации стоит в разы дешевле."""
        cfg = self.cfg
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)

        bg = overlay_background(cfg.get("look.background"), cfg.get("ui.theme"),
                                cfg.get("look.style"), cfg["look.opacity"] / 100)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        radius = cfg["look.radius"]
        p.drawRoundedRect(QRectF(0, 0, self.width, self.height), radius, radius)
        if particles is not None:  # анимация между фоном и текстом, не выходя за скругления
            path = QPainterPath()
            path.addRoundedRect(QRectF(0, 0, self.width, self.height), radius, radius)
            p.save()
            p.setClipPath(path)
            particles.paint(p)
            p.restore()
            if not p.transform().isScaling():  # в уменьшенном предпросмотре кэш был бы размытым
                p.drawPixmap(0, 0, self._content_pixmap(p.device().devicePixelRatioF()))
                return
        self._paint_content(p)

    def _content_pixmap(self, dpr):
        key = (int(self.width), dpr)
        if getattr(self, "_cache_key", None) != key:
            pm = QPixmap(int((self.width + 1) * dpr), int((self.height + 1) * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            q = QPainter(pm)
            q.setRenderHint(QPainter.Antialiasing)
            q.setRenderHint(QPainter.TextAntialiasing)
            self._paint_content(q)
            q.end()
            self._cache, self._cache_key = pm, key
        return self._cache

    def _paint_content(self, p):
        cfg = self.cfg
        x0, x1, y = self.padding, self.width - self.padding, self.padding
        left, right = Qt.AlignLeft | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter
        for r in self.rows:
            h = self._row_h(r)
            rect = QRectF(x0, y, x1 - x0, h)
            k = r[0]
            if k == "sensor_widget_fps":
                self._draw_sensor_widget_fps(p, rect, r[1], r[2], r[3])
            elif k == "sensor_widget_graph":
                self._draw_sensor_widget_graph(p, rect, r[1])
            elif k == "sensor_widget_hardware":
                self._draw_sensor_widget_hardware(p, rect, r[1])
            elif k == "bench_gauge":
                self._draw_bench_gauge(p, rect, r[1], r[2])
            elif k == "bench_fields":
                self._draw_bench_fields(p, rect, r[1], r[2], r[3])
            elif k == "bench_graph":
                self._graph(p, rect.adjusted(0, 3, 0, -3))
            elif k == "diagnostic_graph":
                self._draw_diagnostic_graph(p, rect, r[1], r[2])
            elif k == "diagnostic_fps":
                p.setFont(self.f["val"])
                p.setPen(QColor(cfg["look.color_fps"]))
                p.drawText(rect, left, r[1])
                p.setPen(WHITE)
                p.drawText(rect, Qt.AlignCenter, r[2])
                p.setPen(SOFT)
                p.drawText(rect, right, r[3])
            elif k == "diagnostic_hardware":
                _, title, color, trailing, trailing_width, lines, status = r
                line_height = self.m["val"].height() + 2
                line_rect = QRectF(rect.left(), rect.top(), rect.width(), line_height)
                p.setFont(self.f["val"])
                p.setPen(QColor(color))
                p.drawText(line_rect, left, title)
                p.setPen(QColor(status))
                p.drawText(line_rect, right, trailing)
                values = line_rect.adjusted(self.diagnostic_label_width, 0, -trailing_width, 0)
                for line in lines:
                    for value, value_color, offset, _ in line:
                        p.setPen(QColor(value_color))
                        p.drawText(values.adjusted(offset, 0, 0, 0), left, value)
                    values.translate(0, line_height)
            elif k == "flow":
                self._draw_flow(p, rect, r)
            elif k == "title" and self.flow:
                p.setFont(self.f["big"])
                p.setPen(QColor(r[3]))
                p.drawText(rect, left, r[1])
                p.setFont(self.f["val"])
                p.setPen(WHITE)
                p.drawText(rect, right, r[2])
            elif k == "title":
                p.setFont(self.f["big"])
                p.setPen(WHITE)
                p.drawText(rect, left, r[1])
                p.setPen(QColor(r[3]))
                p.drawText(rect, right, r[2])
            elif k == "small":
                p.setFont(self.f["small"])
                p.setPen(SOFT)
                p.drawText(rect, left, r[1])
            elif k == "head":
                p.setFont(self.f["head"])
                p.setPen(QColor(r[2]))
                p.drawText(rect, left, r[1])
            elif k == "kv":
                p.setFont(self.f["body"])
                p.setPen(QColor(r[3]))
                p.drawText(rect, left, r[1])
                p.setFont(self.f["val"])
                p.setPen(QColor(r[4]) if len(r) > 4 else WHITE)
                p.drawText(rect, right, r[2])
            elif k == "compact":
                self._draw_widget(p, rect, r)
            elif k == "tile_heading":
                p.setFont(self.f["small_bold"])
                p.setPen(QColor(r[2]))
                p.drawText(rect, left, r[1])
                line_start = x0 + self.m["small_bold"].horizontalAdvance(r[1]) + 5
                p.setPen(QColor("#333333"))
                p.drawLine(QPointF(line_start, rect.center().y()), QPointF(x1, rect.center().y()))
            elif k == "cards":
                pitch = (rect.width() + TILE_GAP) / self.card_columns
                x = rect.left()
                for card in r[1]:
                    width = pitch * card[0]
                    cell = QRectF(x, y, width - TILE_GAP, h)
                    self._draw_card(p, cell, card)
                    x += width
            elif k == "panel":
                self._draw_panel(p, rect, r[1])
            elif k == "sep":
                p.setPen(QPen(QColor(255, 255, 255, 45), 1))
                p.drawLine(QPointF(x0, y + h / 2), QPointF(x1, y + h / 2))
            elif self.vertical_panel:
                self._graph(p, rect.adjusted(0, 2, 0, -2))
            else:
                self._graph(p, QRectF(x0, y + 6, x1 - x0, cfg["graph.height"]))
            y += h

    def _draw_flow(self, p, rect, row):
        _, title, color, lines, _, height = row
        accent = QColor(color)
        label_h, value_h = self.m["small"].height(), self.m["val"].height()
        p.setFont(self.f["small_bold"])
        p.setPen(accent)
        if self.columns:
            band = label_h + 5
            tint = QColor(accent)
            tint.setAlpha(32)
            p.fillRect(QRectF(rect.left(), rect.top(), band, height), tint)
            p.save()
            p.translate(rect.left(), rect.bottom())
            p.rotate(-90)
            p.drawText(QRectF(0, 0, height, band), Qt.AlignCenter, title)
            p.restore()
            pitch = (rect.width() - band - 8) / 2
            for i, line in enumerate(lines):
                y = rect.top() + i * (label_h + value_h + 4)
                for j, (name, text, status) in enumerate(line):
                    x = rect.left() + band + 8 + j * pitch
                    p.setFont(self.f["small"])
                    p.setPen(accent)
                    p.drawText(QRectF(x, y, pitch, label_h), Qt.AlignLeft, name)
                    p.setFont(self.f["val"])
                    p.setPen(QColor(status))
                    p.drawText(QRectF(x, y + label_h, pitch, value_h), Qt.AlignLeft, text)
        else:
            p.fillRect(QRectF(rect.left(), rect.top(), 2, height), accent)
            area = rect.adjusted(9, 0, 0, 0)
            p.drawText(area, Qt.AlignLeft | Qt.AlignTop, title)
            area.setHeight(value_h + 3)
            area.translate(0, label_h + 3)
            for line in lines:
                for text, ink, offset, is_label in line:
                    p.setFont(self.f["small" if is_label else "val"])
                    p.setPen(QColor(ink))
                    p.drawText(area.adjusted(offset, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, text)
                area.translate(0, value_h + 3)

    def _draw_panel(self, p, rect, section):
        left = Qt.AlignLeft | Qt.AlignVCenter
        label_height = self.m["small"].height()
        digits_height = self.m["head"].height()
        x = rect.left() + 6
        inner_width = rect.width() - 12
        heading = QRectF(x, rect.top(), inner_width, label_height)
        p.setFont(self.f["small"])
        p.setPen(QColor(section.color))
        p.drawText(heading, left, section.label)
        top = heading.bottom() + 2
        p.setFont(self.f["head"])
        for line in section.headline:
            for text, color, offset, _ in line:
                p.setPen(QColor(color))
                p.drawText(QRectF(x + offset, top, inner_width - offset, digits_height), left, text)
            top += digits_height
        if section.bar is not None:
            fraction, highlight = section.bar
            track = QRectF(x, top + BAR_TOP_GAP, inner_width, BAR_HEIGHT)
            self._draw_segment_bar(p, track, fraction, section.color, highlight)
            top += PANEL_BAR_HEIGHT
        for line in section.details:
            for text, color, offset, is_label in line:
                p.setFont(self.f["small_bold"] if is_label else self.f["small"])
                p.setPen(QColor(color))
                p.drawText(QRectF(x + offset, top, inner_width - offset, self.panel_detail_height), left, text)
            top += self.panel_detail_height

    def _widget_content(self, p, rect, padding):
        panel = rect.adjusted(0, 0, 0, -TILE_GAP)
        radius = min(6, self.cfg["look.radius"])
        p.setPen(Qt.NoPen)
        p.setBrush(self.widget_fill)
        p.drawRoundedRect(panel, radius, radius)
        return panel.adjusted(padding, padding, -padding, -padding)

    def _draw_widget(self, p, rect, row):
        _, color, lines, _, hero, latency, graph = row
        inner = self._widget_content(p, rect, WIDGET_PADDING)
        left = Qt.AlignLeft | Qt.AlignVCenter
        line_rect = QRectF(inner.left(), inner.top(), inner.width(), self.compact_line_height)
        if hero:
            hero_height = self.m["big"].height()
            heading = QRectF(inner.left(), inner.top(), inner.width(), hero_height)
            p.setFont(self.f["big"])
            p.setPen(QColor(color))
            p.drawText(heading, left, hero)
            p.setFont(self.f["small_bold"])
            p.setPen(WHITE)
            p.drawText(heading, Qt.AlignRight | Qt.AlignVCenter, latency)
            line_rect.translate(0, hero_height + 2)
        if graph is not None:
            chart = QRectF(inner.left(), line_rect.top(), inner.width(), self.tile_graph_height)
            p.setPen(QColor("#393939"))
            y = chart.top() + chart.height() * .8
            p.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
            if len(graph) >= 2:
                top = max(25, max(graph) * 1.15)
                self._draw_frametime_line(p, chart, graph, top, QColor(self.cfg["look.color_graph"]))
            line_rect.translate(0, self.tile_graph_height + 3)
        p.setFont(self.f["small"])
        p.setPen(SOFT)
        for line in lines:
            for text, offset in line:
                p.drawText(line_rect.adjusted(offset, 0, 0, 0), left, text)
            line_rect.translate(0, self.compact_line_height)

    def _draw_card(self, p, rect, card):
        _, label, value, value_color, highlight, bar, marker, label_color = card
        inner = self._widget_content(p, rect, TILE_PADDING)
        left = Qt.AlignLeft | Qt.AlignVCenter
        label_height = self.m["small"].height()
        heading = QRectF(inner.left(), inner.top(), inner.width(), label_height)
        p.setFont(self.f["small"])
        if marker:
            p.setPen(QColor(highlight or "#9CA6B8"))
            p.drawText(heading, Qt.AlignRight | Qt.AlignVCenter, marker)
            mark_space = self.m["small"].horizontalAdvance(marker) + 4
            heading.adjust(0, 0, -mark_space, 0)
        p.setPen(QColor(label_color))
        caption = self.m["small"].elidedText(label, Qt.ElideRight, int(heading.width()))
        p.drawText(heading, left, caption)
        p.setFont(self.f["small_bold"])
        p.setPen(QColor(value_color))
        value_height = self.m["small_bold"].height()
        digits = QRectF(inner.left(), inner.top() + label_height, inner.width(), value_height)
        p.drawText(digits, left, value)
        if bar is None:
            return

        track = QRectF(inner.left(), inner.bottom() - 2, inner.width(), 2)
        p.fillRect(track, QColor("#3a3a3a"))
        track.setWidth(track.width() * bar)
        p.fillRect(track, QColor(highlight or label_color))

    @staticmethod
    def _draw_segment_bar(p, rect, bar, label_color, highlight):
        gap = 2
        segment_width = (rect.width() - (BAR_SEGMENTS - 1) * gap) / BAR_SEGMENTS
        fill = QColor(highlight or label_color)
        track = QColor(label_color)
        track.setAlpha(72)
        p.setPen(Qt.NoPen)
        for i in range(BAR_SEGMENTS):
            segment = QRectF(rect.left() + i * (segment_width + gap), rect.top(), segment_width, rect.height())
            fraction = bar * BAR_SEGMENTS - i
            p.setBrush(fill if fraction >= 1 else track)
            p.drawRoundedRect(segment, 1.5, 1.5)
            if 0 < fraction < 1:
                segment.setWidth(segment_width * fraction)
                p.setBrush(fill)
                p.drawRoundedRect(segment, 1.5, 1.5)

    def _draw_sensor_widget_fps(self, p, rect, fps, latency, low):
        p.setFont(self.f["big"])
        p.setPen(QColor(self.cfg["look.color_fps"]))
        p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, fps)
        height = self.m["small_bold"].height()
        top = rect.center().y() - (bool(latency) + bool(low)) * height / 2
        for text, font, color in ((latency, "small_bold", WHITE), (low, "small", SOFT)):
            if text:
                p.setFont(self.f[font])
                p.setPen(color)
                p.drawText(QRectF(rect.left(), top, rect.width(), height), Qt.AlignRight | Qt.AlignVCenter, text)
                top += height

    def _draw_sensor_widget_graph(self, p, rect, samples):
        chart = QRectF(rect.left(), rect.top() + 1, rect.width(), self.sensor_widget_graph)
        p.setPen(QColor("#393939"))
        for fraction in (.25, .8):
            y = chart.top() + fraction * chart.height()
            p.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        if len(samples) >= 2:
            top = max(25, max(samples) * 1.15)
            self._draw_frametime_line(p, chart, samples, top, QColor(self.cfg["look.color_graph"]))
        p.setFont(self.f["small"])
        p.setPen(SOFT)
        footer = QRectF(rect.left(), chart.bottom() + 2, rect.width(), self.m["small"].height())
        p.drawText(footer, Qt.AlignLeft, f"Время кадра · {self.cfg['graph.seconds']} с")
        p.drawText(footer, Qt.AlignRight, f"{samples[-1]:.1f} мс" if samples else "—")

    def _draw_sensor_widget_hardware(self, p, rect, sections):
        p.setPen(QColor("#333333"))
        y = rect.top() + 3
        p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        gap = 8
        width = (rect.width() - gap * (len(sections) - 1)) / len(sections)
        for index, section in enumerate(sections):
            x = rect.left() + index * (width + gap)
            if index:
                p.setPen(QColor("#333333"))
                p.drawLine(QPointF(x - gap / 2, y + 4), QPointF(x - gap / 2, rect.bottom()))
            self._draw_sensor_widget_section(p, QRectF(x, y + 4, width, rect.height() - 7), section)

    def _draw_sensor_widget_section(self, p, rect, section):
        left, right = Qt.AlignLeft | Qt.AlignVCenter, Qt.AlignRight | Qt.AlignVCenter
        header = QRectF(rect.left(), rect.top(), rect.width(), self.m["val"].height())
        p.setFont(self.f["val"])
        p.setPen(QColor(section.color))
        p.drawText(header, left, section.title)
        top = header.bottom()
        if section.temperature:
            text, color = section.temperature
            p.setPen(QColor(color))
            p.drawText(header, right, text)
        if section.load:
            text, color, reading = section.load
            p.setPen(QColor(color))
            p.drawText(header, Qt.AlignCenter if section.temperature else right, text)
            p.fillRect(QRectF(rect.left(), top + 2, rect.width(), 3), QColor("#3a3a3a"))
            if reading is not None:
                fill = rect.width() * max(0, min(1, reading / 100))
                p.fillRect(QRectF(rect.left(), top + 2, fill, 3), QColor(section.color if color == WHITE else color))
            top += 6
        gap = 7
        for line in section.lines:
            width = (rect.width() - gap * (len(line) - 1)) / len(line)
            for index, (label, value, color) in enumerate(line):
                cell = QRectF(rect.left() + index * (width + gap), top, width, self.sensor_widget_line)
                p.setFont(self.f["small"])
                p.setPen(SOFT)
                p.drawText(cell, left, label)
                p.setFont(self.f["small_bold"])
                p.setPen(QColor(color))
                p.drawText(cell, right, value)
                p.setPen(QColor("#262626"))
                p.drawLine(cell.bottomLeft(), cell.bottomRight())
            top += self.sensor_widget_line

    def _draw_bench_gauge(self, p, rect, channels, fps):
        diameter = self.gauge_diameter
        center_x = rect.center().x()
        baseline = rect.top() + diameter // 2 + 2
        stroke = max(3, diameter / 29)
        for index, _, color, reading, status in channels:
            radius = diameter * (0.48 - 0.08 * index) - stroke / 2
            arc = QRectF(center_x - radius, baseline - radius, 2 * radius, 2 * radius)
            p.setPen(QPen(QColor("#3a3a3a"), stroke, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc, 180 * 16, -180 * 16)
            if reading is not None and reading > 0:
                arc_color = color if status == WHITE else status
                p.setPen(QPen(QColor(arc_color), stroke, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(arc, 180 * 16, -round(180 * 16 * min(100, reading) / 100))

        if fps:
            size = min(round(self.cfg["look.font_size"] * 1.75), diameter // 6)
            fonts, metrics = _fonts(size)
            label_height = self.m["small"].height()
            value_height = metrics["val"].height()
            top = baseline - label_height - value_height if channels else rect.top()
            p.setFont(fonts["val"])
            p.setPen(QColor(self.cfg["look.color_fps"]))
            p.drawText(QRectF(rect.left(), top, rect.width(), value_height), Qt.AlignCenter, fps)
            p.setFont(self.f["small"])
            p.setPen(SOFT)
            p.drawText(QRectF(rect.left(), top + value_height, rect.width(), label_height), Qt.AlignCenter, "FPS")

        if channels:
            width = rect.width() / len(channels)
            height = self.m["small_bold"].height()
            p.setFont(self.f["small_bold"])
            for column, (_, title, color, reading, status) in enumerate(channels):
                cell = QRectF(rect.left() + column * width, baseline + 4, width, height)
                p.setPen(QColor(color))
                p.drawText(cell, Qt.AlignCenter, title)
                p.setPen(QColor(status))
                p.drawText(cell.translated(0, height), Qt.AlignCenter, _n(reading, "{:.0f} %"))

    def _draw_bench_fields(self, p, rect, title, color, lines):
        height = self.m["small_bold"].height() + 1
        top = rect.top() + 2
        align = Qt.AlignLeft | Qt.AlignVCenter
        if title:
            p.setPen(QPen(QColor(255, 255, 255, 35), 1))
            p.drawLine(QPointF(rect.left(), top), QPointF(rect.right(), top))
            top += 3
            p.setFont(self.f["small_bold"])
            p.setPen(QColor(color))
            p.drawText(QRectF(rect.left(), top, rect.width(), height), align, title)
            top += height
        for line in lines:
            for text, text_color, offset, is_label in line:
                p.setFont(self.f["small"] if is_label or not title else self.f["small_bold"])
                p.setPen(QColor(text_color))
                p.drawText(QRectF(rect.left() + offset, top, rect.width() - offset, height), align, text)
            top += height

    def _draw_diagnostic_graph(self, p, rect, samples, scale):
        header = QRectF(rect.left(), rect.top(), rect.width(), self.m["val"].height())
        p.setFont(self.f["val"])
        p.setPen(WHITE)
        p.drawText(header, Qt.AlignLeft, "Время кадра")
        p.drawText(header, Qt.AlignRight, f"{samples[-1]:.1f} мс" if samples else "нет данных")

        font = self.m["small"]
        chart = QRectF(rect.left() + font.horizontalAdvance(f"{scale} мс") + 8,
                       header.bottom() + font.height() / 2, 0, self.cfg["graph.height"])
        chart.setRight(rect.right())
        p.setFont(self.f["small"])
        for index, tick in enumerate((f"{scale} мс", f"{scale / 2:g}", "0")):
            y = chart.top() + index * chart.height() / 2
            p.setPen(QPen(QColor(255, 255, 255, 45), 1))
            p.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
            p.setPen(SOFT)
            text = QRectF(rect.left(), y - font.height() / 2, chart.left() - rect.left() - 8, font.height())
            p.drawText(text, Qt.AlignRight | Qt.AlignVCenter, tick)
        if len(samples) >= 2:
            self._draw_frametime_line(p, chart, samples, scale, QColor(self.cfg["look.color_graph"]))
        p.setPen(SOFT)
        footer = QRectF(chart.left(), chart.bottom() + font.height() / 2 + 2, chart.width(), font.height())
        p.drawText(footer, Qt.AlignLeft, f"−{self.cfg['graph.seconds']} с")
        p.drawText(footer, Qt.AlignRight, "Сейчас")

    @staticmethod
    def _draw_frametime_line(p, rect, samples, top, color):
        n = max(2, int(rect.width()))
        if len(samples) > n:
            step = len(samples) / n
            samples = [max(samples[int(i * step):max(int(i * step) + 1, int((i + 1) * step))])
                       for i in range(n)]
        dx = rect.width() / (len(samples) - 1)
        poly = QPolygonF([QPointF(rect.left() + i * dx, rect.bottom() - min(v, top) / top * rect.height())
                          for i, v in enumerate(samples)])
        p.setPen(QPen(color, 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(poly)

    def _graph(self, p, rect):
        p.save()
        if not (self.compact or self.vertical_panel or self.flow):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 180))
            p.drawRect(rect)
        color = QColor(self.cfg["look.color_graph"])
        fts = (self.snap.get("fps") or {}).get("frametimes") or []

        if len(fts) >= 2:
            top = max(33.4, max(fts) * 1.15)
            self._draw_frametime_line(p, rect, fts, top, color)
            label = f"{fts[-1]:.1f} мс" if self.flow else f"{fts[-1]:.1f} ms"
        else:
            label = "нет данных"

        f = QFont(self.f["small"])
        f.setBold(True)
        p.setFont(f)
        p.setPen(SOFT if self.flow else color)
        alignment = Qt.AlignTop if self.flow else Qt.AlignBottom
        p.drawText(rect.adjusted(5, 0, 0, -4), Qt.AlignLeft | alignment, label)
        p.restore()


def demo_snapshot(t):
    """Демо-данные для предпросмотра, когда игра не запущена."""
    rnd = random.Random(int(t * 2))
    fts = [6.9 + rnd.uniform(-0.25, 0.25) for _ in range(500)]
    for i in (rnd.randint(60, 200), rnd.randint(280, 450)):
        fts[i] = rnd.uniform(11, 18)
    return {
        "fps": {"fps": rnd.randint(140, 148), "avg": 142, "low1": 101, "low01": 77,
                "latency": 17.6, "process": "game.exe", "frametimes": fts},
        "gpu": {"name": "NVIDIA GeForce RTX 5060 Ti", "load": 95, "temp": 63, "clock": 2426,
                "voltage": 0.95, "power": 160, "fan_rpm": 1450, "fan_pct": 42, "hotspot": 74,
                "mem_temp": 70, "mem_clock": 28000, "vram_used": 9.8 * GIB, "vram_total": 16 * GIB},
        "cpu": {"name": "AMD Ryzen 7 7800X3D 8-Core Processor", "load": 36, "temp": 68,
                "clock": 4983, "power": 73},
        "ram": {"used": 14.2 * GIB, "total": 32 * GIB, "load": 44, "speed": 6000},
    }


class OverlayWindow(QWidget):
    """Прозрачное окно поверх всех окон, клики проходят сквозь него."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.can_position = not QGuiApplication.platformName().startswith("wayland")
        self.model = None
        self.indicator = Indicator()
        self.history = SensorHistory()
        self._cfg, self._w = None, 0
        self.anim = make_overlay_animator(lambda _: self.update())

    def refresh(self, snap, cfg, visible=True):
        if not (visible and cfg["general.enabled"]):
            self.hide()
            self.indicator = Indicator()
            return
        screen = overlay_screen(cfg)
        self.model = OverlayModel(snap, cfg, self.indicator, history=self.history, screen=screen)
        # ширина только растёт (сбрасывается при смене настроек), иначе окно
        # дёргается каждый раз, когда меняется длина какого-нибудь числа
        if cfg is not self._cfg:
            self._cfg, self._w = cfg, 0
        self._w = max(self._w, self.model.width)
        if self.model.vertical_panel:
            self._w = min(self._w, self.model.panel_width_limit + 2 * self.model.padding)
        self.model.width = self._w
        w, h = int(self.model.width) + 1, int(self.model.height) + 1
        if self.size().width() != w or self.size().height() != h:
            self.resize(w, h)

        if self.can_position and screen is not None:
            geo = screen.geometry()
            pos = cfg["general.position"]
            dx, dy = max(0, geo.width() - w), max(0, geo.height() - h)
            ox = min(dx, max(0, cfg["general.offset_x"]))
            oy = min(dy, max(0, cfg["general.offset_y"]))
            x = geo.left() + (ox if "слева" in pos else dx - ox)
            y = geo.top() + (oy if "Вверху" in pos else dy - oy)
            if self.x() != x or self.y() != y:
                self.move(x, y)

        self.anim.resize(w, h)
        self.anim.set_kind(overlay_effect(cfg))
        if not self.isVisible():
            self.show()
        if self.can_position:
            self.raise_()  # игры в borderless иногда перекрывают topmost-окна
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        self.anim.set_running(True)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.history.clear()
        self.anim.set_running(False)  # оверлей скрыт — анимация не крутится

    def paintEvent(self, _):
        if self.model:
            p = QPainter(self)
            self.model.paint(p, self.anim.system)

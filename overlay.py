"""Отрисовка оверлея. Один и тот же OverlayModel рисует и окно поверх игры,
и предпросмотр в настройках — поэтому они всегда выглядят одинаково."""
import random
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import QWidget

from config import COMPACT_OVERLAY_STYLE, GAME_OVERLAY_STYLE, VERTICAL_PANEL_STYLE
from effects import Animator
from indication import Indicator
from metrics import GIB, METRICS, SECTION_TITLES, dial_reading, metric_reading
from themes import THEMES

PAD = 12
WHITE = QColor("#FFFFFF")
SOFT = QColor("#D8D8D8")
DIAL_COLUMNS = 3
DIAL_GAP = 8
COMPACT_GAP = 7
WIDGET_PADDING = 7
WIDGET_GAP = 5
HISTORY_SECONDS = 8
TREND_SECONDS = 5
BAR_KEYS = {"load", "vram", "used", "fan_pct"}
TEMPERATURE_KEYS = {"temp", "hotspot", "mem_temp"}
TREND_MIN_CHANGE = {"clock": 50, "mem_clock": 50, "speed": 50, "power": 3}
BAR_SEGMENTS = 10
BAR_HEIGHT = 4
BAR_TOP_GAP = 4
PANEL_BAR_HEIGHT = BAR_TOP_GAP + BAR_HEIGHT + 2
COMPACT_SECTIONS = {"gpu": "GPU", "cpu": "CPU", "ram": "ОЗУ"}
COMPACT_LABELS = {
    "load": "Загр.", "temp": "Темп.", "clock": "Част.", "voltage": "Напр.", "power": "Мощн.",
    "fan_rpm": "Вент. RPM", "fan_pct": "Вент. %", "hotspot": "Hotspot", "mem_temp": "Пам. °C",
    "mem_clock": "Пам. МГц", "vram": "VRAM", "used": "Занято", "speed": "Скорость",
}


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
        self.use_dials = cfg.get("look.style") == GAME_OVERLAY_STYLE
        self.compact = cfg.get("look.style") == COMPACT_OVERLAY_STYLE
        self.vertical_panel = cfg.get("look.style") == VERTICAL_PANEL_STYLE
        self.padding = 5 if self.compact else 8 if self.vertical_panel else PAD
        if self.vertical_panel:
            screen = screen or overlay_screen(cfg)
            available = screen.geometry().width() - cfg["general.offset_x"] - 1 if screen else 800
            self.panel_width_limit = max(120, available) - 2 * self.padding
            self.panel_min_width = max(cfg["look.width"] - 2 * self.padding, cfg["look.font_size"] * 10 + 12)
            self.panel_graph_height = max(18, round(cfg["graph.height"] / 3))
            self.panel_detail_height = max(self.m["small"].height(), self.m["small_bold"].height())
        if self.compact:
            self.compact_line_height = max(self.m["body"].height(), self.m["val"].height()) + 2
            self.compact_wrap_width = cfg["look.width"] - 2 * (self.padding + WIDGET_PADDING)
            self.widget_fill = QColor(245, 247, 255, round(29 * cfg["look.opacity"] / 100))
            self.card_min_width = max(88, cfg["look.font_size"] * 7)
            self.card_columns = max(1, min(3, (cfg["look.width"] - 2 * self.padding + WIDGET_GAP)
                                           // (self.card_min_width + WIDGET_GAP)))
            self.history, self.demo = history, demo
            self.now = time.monotonic()
        elif history is not None:
            history.clear()
        self.indicator = indicator or Indicator()
        self.indicator.begin(cfg)
        self.rows = self._compose()
        self.indicator.end()
        if self.use_dials:
            self._measure_dials()
        min_width = cfg["look.width"]
        if self.vertical_panel:
            min_width = min(min_width, self.panel_width_limit + 2 * self.padding)
        self.width = max(min_width, max((self._row_w(r) for r in self.rows), default=0) + 2 * self.padding)
        self.height = sum(self._row_h(r) for r in self.rows) + 2 * self.padding

    # ---------- что показываем ----------
    def _compose(self):
        """Блоки и показатели идут в порядке, заданном перетаскиванием в настройках."""
        if self.vertical_panel:
            return self._panel_rows()
        rows = []
        for block in self.cfg["layout.blocks"]:
            if block == "fps":
                self._fps_block(rows)
            elif block == "graph":
                if self.cfg["graph.show"]:
                    rows.append(("graph",))
            else:
                self._section(block, rows)
        if not self.compact:
            return rows
        grouped, cards = [], []
        for row in rows:
            if row[0] == "card":
                cards.append(row)
                if len(cards) == self.card_columns:
                    grouped.append(("cards", cards))
                    cards = []
            else:
                if cards:
                    grouped.append(("cards", cards))
                    cards = []
                grouped.append(row)
        if cards:
            grouped.append(("cards", cards))
        return grouped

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
        if self.compact:
            items = [f"{label} {_n(fps.get(key))}" for label, key in stats]
            if cfg["fps.latency"]:
                items.append(f"Latency {latency}")
            if cfg["fps.window"]:
                process = f"Окно: {fps.get('process') or '—'}"
                body = self.m["body"]
                width = max(body.horizontalAdvance("Окно: …"), self.compact_wrap_width)
                process = body.elidedText(process, Qt.ElideRight, width)
                items.append(process)
            self._compact_fps(rows, color, items, _n(value))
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
        if not self.compact:
            if rows:
                rows.append(("sep",))
            title = "ОЗУ" if sec == "ram" else short_name(d.get("name")) or SECTION_TITLES[sec]
            rows.append(("head", title, color))
        by_key = {m[0]: m for m in METRICS[sec]}
        dials = []
        for key in cfg[f"layout.{sec}"]:
            m = by_key.get(key)
            if m and cfg[f"{sec}.{key}"]:
                value = m[2](d) or "—"
                status_color = self.indicator.color(sec, key, d, value_color)
                if self.compact:
                    label = f"{COMPACT_SECTIONS[sec]} · {COMPACT_LABELS.get(key, m[1])}"
                    reading = metric_reading(sec, key, d)
                    highlight = status_color if status_color != value_color else None
                    bar, marker = None, ""
                    if key in BAR_KEYS:
                        bar = max(0, min(1, reading / 100)) if reading is not None else 0
                    elif key in TEMPERATURE_KEYS and reading is not None:
                        marker = "●"
                    elif key in TREND_MIN_CHANGE:
                        marker = self._trend_arrow(sec, key, reading)
                    rows.append(("card", label, value if reading is not None else "—", status_color,
                                 highlight, bar, marker, color))
                    continue
                if not self.use_dials:
                    rows.append(("kv", m[1], value, color, status_color))
                    continue
                fraction, limit = dial_reading(sec, key, d)
                if fraction is None:
                    value = "—"
                arc_color = color if status_color == value_color else status_color
                number, _, unit = value.rpartition(" ")
                dials.append((m[1], number or unit, unit if number else "", color, status_color,
                              arc_color, fraction, limit))
        for first in range(0, len(dials), DIAL_COLUMNS):
            rows.append(("dials", dials[first:first + DIAL_COLUMNS]))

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

    def _compact_fps(self, rows, color, items, hero):
        lines = []
        line, width = [], 0
        widest = self.m["val"].horizontalAdvance("FPS") + COMPACT_GAP + self.m["big"].horizontalAdvance(hero)
        for text in items:
            item_width = self.m["body"].horizontalAdvance(text)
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
        rows.append(("compact", "FPS", color, lines, widest, hero))

    def _measure_dials(self):
        scale = self.cfg.get("look.dial_size", 100) / 100
        size = self.cfg["look.font_size"]
        self.dial_f, self.dial_m = _fonts(max(8, round(size * scale)))
        small, val = self.dial_m["small"], self.dial_m["val"]
        widest_value = widest_word = 0
        for row in self.rows:
            if row[0] != "dials":
                continue
            for label, number, unit, *_ in row[1]:
                widest_value = max(widest_value, val.horizontalAdvance(number), small.horizontalAdvance(unit))
                widest_word = max(widest_word, *(small.horizontalAdvance(word) for word in label.split()))
        self.dial_diameter = max(round(max(58, 4 * size + 12) * scale), widest_value + round(16 * scale))
        self.dial_cell_width = max(self.dial_diameter + 8, widest_word + 8)
        self.dial_face_height = round(self.dial_diameter * 0.75) + 14
        self.dial_label_height = 2 * small.lineSpacing() + 2
        self.dial_gap = round(DIAL_GAP * scale)
        self.dial_stroke = max(2, 3 * scale)

    # ---------- размеры ----------
    def _row_h(self, r):
        k = r[0]
        if k == "title":
            return self.m["big"].height()
        if k == "small":
            return self.m["small"].height()
        if k == "head":
            return self.m["head"].height() + 2
        if k == "kv":
            return self.m["body"].height()
        if k == "compact":
            return (2 * WIDGET_PADDING + WIDGET_GAP + self.m["big"].height() + 2
                    + len(r[3]) * self.compact_line_height)
        if k == "cards":
            bar_height = BAR_HEIGHT + BAR_TOP_GAP if any(card[5] is not None for card in r[1]) else 0
            return (2 * WIDGET_PADDING + WIDGET_GAP + self.m["small"].height()
                    + self.m["val"].height() + bar_height)
        if k == "panel":
            section = r[1]
            bar_height = PANEL_BAR_HEIGHT if section.bar is not None else 0
            return (self.m["small"].height() + 2 + len(section.headline) * self.m["head"].height()
                    + bar_height + len(section.details) * self.panel_detail_height)
        if k == "dials":
            return self.dial_face_height + self.dial_label_height + self.dial_gap
        if k == "sep":
            return 11
        if self.compact:
            return self.cfg["graph.height"] + 2 * WIDGET_PADDING + WIDGET_GAP
        if self.vertical_panel:
            return self.panel_graph_height + 4
        return self.cfg["graph.height"] + 8  # graph

    def _row_w(self, r):
        k = r[0]
        if k == "title":
            return self.m["big"].horizontalAdvance(r[1]) + 30 + self.m["big"].horizontalAdvance(r[2])
        if k == "small":
            return self.m["small"].horizontalAdvance(r[1])
        if k == "head":
            return self.m["head"].horizontalAdvance(r[1])
        if k == "kv":
            return self.m["body"].horizontalAdvance(r[1]) + 24 + self.m["val"].horizontalAdvance(r[2])
        if k == "compact":
            return r[4] + 2 * WIDGET_PADDING
        if k == "cards":
            value_width = max(self.m["val"].horizontalAdvance(card[2]) for card in r[1])
            card_width = max(self.card_min_width, value_width + 2 * WIDGET_PADDING)
            return self.card_columns * card_width + (self.card_columns - 1) * WIDGET_GAP
        if k == "panel":
            return r[1].width
        if k == "dials":
            return DIAL_COLUMNS * self.dial_cell_width + (DIAL_COLUMNS - 1) * self.dial_gap
        return 0

    # ---------- отрисовка ----------
    def paint(self, p: QPainter, particles=None):
        """Фон → частицы → текст. Если есть анимация, текст рисуется один раз в картинку
        (кэш живёт, пока не пришли новые данные), а на каждом кадре только копируется —
        так кадр анимации стоит в разы дешевле."""
        cfg = self.cfg
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)

        bg = QColor(14, 15, 19) if self.compact or self.vertical_panel else QColor(12, 12, 14)
        bg.setAlphaF(cfg["look.opacity"] / 100)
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
            if k == "title":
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
            elif k == "cards":
                width = (rect.width() - (self.card_columns - 1) * WIDGET_GAP) / self.card_columns
                for column, card in enumerate(r[1]):
                    cell = QRectF(rect.left() + column * (width + WIDGET_GAP), y, width, h)
                    self._draw_card(p, cell, card)
            elif k == "panel":
                self._draw_panel(p, rect, r[1])
            elif k == "dials":
                cell_width = (rect.width() - (DIAL_COLUMNS - 1) * self.dial_gap) / DIAL_COLUMNS
                for column, dial in enumerate(r[1]):
                    cell = QRectF(x0 + column * (cell_width + self.dial_gap), y, cell_width, h)
                    self._draw_dial(p, cell, dial)
            elif k == "sep":
                p.setPen(QPen(QColor(255, 255, 255, 45), 1))
                p.drawLine(QPointF(x0, y + h / 2), QPointF(x1, y + h / 2))
            elif self.compact:
                self._graph(p, self._widget_content(p, rect))
            elif self.vertical_panel:
                self._graph(p, rect.adjusted(0, 2, 0, -2))
            else:
                self._graph(p, QRectF(x0, y + 6, x1 - x0, cfg["graph.height"]))
            y += h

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

    def _widget_content(self, p, rect):
        panel = rect.adjusted(0, 0, 0, -WIDGET_GAP)
        radius = min(10, self.cfg["look.radius"])
        p.setPen(Qt.NoPen)
        p.setBrush(self.widget_fill)
        p.drawRoundedRect(panel, radius, radius)
        return panel.adjusted(WIDGET_PADDING, WIDGET_PADDING, -WIDGET_PADDING, -WIDGET_PADDING)

    def _draw_widget(self, p, rect, row):
        _, label, color, lines, _, hero = row
        inner = self._widget_content(p, rect)
        left = Qt.AlignLeft | Qt.AlignVCenter
        line_rect = QRectF(inner.left(), inner.top(), inner.width(), self.compact_line_height)
        p.setFont(self.f["val"])
        p.setPen(WHITE)
        hero_height = self.m["big"].height()
        heading = QRectF(inner.left(), inner.top(), inner.width(), hero_height)
        p.drawText(heading, left, label)
        p.setFont(self.f["big"])
        p.setPen(QColor(color))
        p.drawText(heading, Qt.AlignRight | Qt.AlignVCenter, hero)
        line_rect.translate(0, hero_height + 2)

        p.setFont(self.f["body"])
        p.setPen(SOFT)
        for line in lines:
            for text, offset in line:
                p.drawText(line_rect.adjusted(offset, 0, 0, 0), left, text)
            line_rect.translate(0, self.compact_line_height)

    def _draw_card(self, p, rect, card):
        _, label, value, value_color, highlight, bar, marker, label_color = card
        inner = self._widget_content(p, rect)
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
        p.setFont(self.f["val"])
        p.setPen(QColor(value_color))
        value_height = self.m["val"].height()
        digits = QRectF(inner.left(), inner.top() + label_height, inner.width(), value_height)
        p.drawText(digits, left, value)
        if bar is None:
            return

        self._draw_segment_bar(p, QRectF(inner.left(), digits.bottom() + BAR_TOP_GAP, inner.width(), BAR_HEIGHT),
                               bar, label_color, highlight)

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

    def _draw_dial(self, p, cell, dial):
        label, number, unit, label_color, value_color, arc_color, fraction, limit = dial
        diameter = self.dial_diameter
        arc = QRectF(cell.center().x() - diameter / 2, cell.top() + 3, diameter, diameter)
        start, sweep = 210 * 16, -240 * 16
        p.setPen(QPen(QColor(255, 255, 255, 56), self.dial_stroke, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc, start, sweep)
        if fraction:
            p.setPen(QPen(QColor(arc_color), self.dial_stroke, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc, start, round(sweep * fraction))

        p.setFont(self.dial_f["val"])
        p.setPen(QColor(value_color))
        value_height = self.dial_m["val"].height()
        value_y = arc.center().y() - (value_height if unit else value_height / 2)
        p.drawText(QRectF(cell.left(), value_y, cell.width(), value_height), Qt.AlignCenter, number)
        if unit:
            p.setFont(self.dial_f["small"])
            p.setPen(SOFT)
            p.drawText(QRectF(cell.left(), value_y + value_height, cell.width(), self.dial_m["small"].height()),
                       Qt.AlignCenter, unit)

        p.setFont(_fonts(8)[0]["small"])
        p.setPen(SOFT)
        scale = QRectF(arc.left() + 2, arc.top() + diameter * 0.75 + 2, diameter - 4, 9)
        p.drawText(scale, Qt.AlignLeft | Qt.AlignVCenter, "0")
        p.drawText(scale, Qt.AlignRight | Qt.AlignVCenter, str(limit))

        p.setFont(self.dial_f["small"])
        p.setPen(QColor(label_color))
        caption = QRectF(cell.left() + 2, cell.top() + self.dial_face_height,
                         cell.width() - 4, self.dial_label_height)
        p.drawText(caption, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, label)

    def _graph(self, p, rect):
        p.save()
        if not (self.compact or self.vertical_panel):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 180))
            p.drawRect(rect)
        color = QColor(self.cfg["look.color_graph"])
        fts = (self.snap.get("fps") or {}).get("frametimes") or []

        if len(fts) >= 2:
            n = max(2, int(rect.width()))
            if len(fts) > n:  # прореживание: максимум в каждой корзине, чтобы не терять пики
                step = len(fts) / n
                fts_d = []
                for i in range(n):
                    a = int(i * step)
                    fts_d.append(max(fts[a:max(a + 1, int((i + 1) * step))]))
            else:
                fts_d = fts
            top = max(33.4, max(fts_d) * 1.15)
            dx = rect.width() / (len(fts_d) - 1)
            poly = QPolygonF([QPointF(rect.left() + i * dx, rect.bottom() - min(v, top) / top * rect.height())
                              for i, v in enumerate(fts_d)])
            p.setPen(QPen(color, 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(poly)
            label = f"{fts[-1]:.1f} ms"
        else:
            label = "нет данных"

        f = QFont(self.f["small"])
        f.setBold(True)
        p.setFont(f)
        p.setPen(color)
        p.drawText(rect.adjusted(5, 0, 0, -4), Qt.AlignLeft | Qt.AlignBottom, label)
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

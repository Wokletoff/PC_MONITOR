"""Настраиваемые пороги и гистерезис, без зависимости от Qt."""
import math
import re

# ключ, подпись, предупреждение, критический порог, максимум, единица
RULES = (
    ('gpu.load', 'Загрузка ГП', 90, 99, 100, ' %'),
    ('gpu.temp', 'Температура ГП', 75, 85, 150, ' °C'),
    ('gpu.hotspot', 'Hotspot ГП', 95, 105, 150, ' °C'),
    ('gpu.vram', 'Видеопамять', 85, 95, 100, ' %'),
    ('cpu.load', 'Загрузка ЦП', 85, 95, 100, ' %'),
    ('cpu.temp', 'Температура ЦП', 80, 90, 150, ' °C'),
    ('ram.load', 'ОЗУ', 80, 95, 100, ' %'),
)
DEFAULTS = {'ind.enabled': True, 'ind.warning_color': '#FFB020',
            'ind.critical_color': '#FF4545', 'ind.hysteresis': 2}
for key, _, warning, critical, _, _ in RULES:
    DEFAULTS.update({f'ind.{key}.enabled': True, f'ind.{key}.warning': warning,
                     f'ind.{key}.critical': critical})


def normalize(cfg):
    for key, _, w, c, maximum, _ in RULES:
        prefix = f'ind.{key}.'
        warning = max(0, min(maximum - 1, cfg.get(prefix+'warning', w)))
        critical = max(warning + 1, min(maximum, cfg.get(prefix+'critical', c)))
        cfg[prefix+'warning'], cfg[prefix+'critical'] = warning, critical
    cfg['ind.hysteresis'] = max(0, min(10, cfg.get('ind.hysteresis', 2)))
    for key in ('ind.warning_color', 'ind.critical_color'):
        if not re.fullmatch(r'#[0-9a-fA-F]{6}', cfg.get(key, '')):
            cfg[key] = DEFAULTS[key]
    return cfg


def finite(v):
    return isinstance(v, (int, float)) and math.isfinite(v)


def ratio(used, total):
    return 100 * used / total if finite(used) and finite(total) and total > 0 else None


class Indicator:
    def __init__(self):
        self.states = {}
        self.signature = None

    def begin(self, cfg):
        signature = tuple(cfg.get(k, v) for k, v in DEFAULTS.items())
        if signature != self.signature:
            self.states.clear()
            self.signature = signature
        self.cfg = cfg
        self.active = set()

    def end(self):
        self.states = {k: v for k, v in self.states.items() if k in self.active}

    def color(self, sec, key, data, normal):
        rule = 'ram.load' if sec == 'ram' and key == 'used' else f'{sec}.{key}'
        prefix = f'ind.{rule}.'
        cfg = self.cfg
        if not cfg.get('ind.enabled', True) or not cfg.get(prefix+'enabled', False):
            return normal
        if key == 'vram':
            value = ratio(data.get('vram_used'), data.get('vram_total'))
        elif sec == 'ram' and key in ('used', 'load'):
            value = data.get('load')
            if not finite(value):
                value = ratio(data.get('used'), data.get('total'))
        else:
            value = data.get(key)
        if not finite(value):
            self.states.pop(rule, None)
            return normal
        self.active.add(rule)
        w, c = cfg[prefix+'warning'], cfg[prefix+'critical']
        h = min(cfg.get('ind.hysteresis', 2), c-w, w)
        previous = self.states.get(rule, 0)
        if value >= c or (previous == 2 and value >= c-h and h > 0):
            state = 2
        elif value >= w or (previous >= 1 and value >= w-h and h > 0):
            state = 1
        else:
            state = 0
        self.states[rule] = state
        return cfg['ind.critical_color'] if state == 2 else cfg['ind.warning_color'] if state == 1 else normal

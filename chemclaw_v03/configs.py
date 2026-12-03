"""Simulation configuration loading independent of the physics backend."""

from copy import deepcopy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'configs'
LAYOUTS = ('grid', 'services', 'split')


def read_config(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _merge(base, updates):
    result = deepcopy(base)
    for name, value in updates.items():
        if isinstance(value, dict) and isinstance(result.get(name), dict):
            result[name] = _merge(result[name], value)
        else:
            result[name] = deepcopy(value)
    return result


def load_layout(layout_id='grid'):
    if layout_id == 'layout_v03_default':
        layout_id = 'grid'
    if layout_id not in LAYOUTS:
        raise ValueError(f'Unknown v0.3 layout: {layout_id}')
    data = read_config(CONFIG / 'layouts' / f'{layout_id}.json')
    return _merge(load_layout(data['extends']), data) if 'extends' in data else data


def load_registry():
    return read_config(CONFIG / 'module_registry.json')

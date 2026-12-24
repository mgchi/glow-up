"""The settings that `glow-up config` shows and changes. Paths and projects are not among them."""

import json
import re
from pathlib import Path

from addons.refresh import refresh_settings
from context_store import CAPTURE_DAYS, Problem, Settings, atomic_text, installed_home, lock, read_settings, save_settings
from second_opinion import DEFAULTS, EFFORTS, MODEL, NAMES, TIMEOUT

# The default, what is allowed (a pattern, or the lowest and highest number), and the meaning.
OPTIONS = {
    'capture_days': (CAPTURE_DAYS, (1, 30), 'Days to keep what you typed. A line can be saved for as long.'),
    'ask.timeout': (TIMEOUT, (1, 3600), 'Seconds to wait for a second opinion.'),
    **{f'ask.{name}.{field}': (default, MODEL if field == 'model' else re.compile('|'.join(EFFORTS)), f'The {field} that {NAMES[name]} answers with.')
       for name, defaults in DEFAULTS.items() for field, default in defaults.items()},
    **{f'refresh.{name}': option for name, option in refresh_settings.OPTIONS.items()},
}


def value_of(raw: dict, key: str) -> object:
    for part in key.split('.'):
        raw = raw.get(part) if isinstance(raw, dict) else None
    # Earlier releases wrote these for a value that follows the default.
    return None if raw in ('', 'toolkit-default') else raw


def line(raw: dict, key: str) -> str:
    default, value = OPTIONS[key][0], value_of(raw, key)
    return f'{key} = {json.dumps(default if value is None else value)}' + (f' (default {json.dumps(default)})' if value not in (None, default) else '')


def limits(key: str) -> str:
    default, bounds, _ = OPTIONS[key]
    if isinstance(default, bool):
        return 'true or false'
    return bounds.pattern.replace('|', ', ') if key.endswith('.effort') else 'text' if isinstance(default, str) else f'{bounds[0]:g} to {bounds[1]:g}'


def known(key: str | None) -> list[str]:
    found = [name for name in OPTIONS if name == key or name.startswith(f'{key}.')]
    if not found:
        raise Problem(f'There is no setting {key}. glow-up config show lists them.')
    return found


def show(settings_path: Path, key: str | None) -> list[str]:
    raw = read_settings(settings_path)
    if key in OPTIONS:
        return [line(raw, key), f'{OPTIONS[key][2]} It takes {limits(key)}.']
    if key:
        return [line(raw, name) for name in known(key)]
    refresh = value_of(raw, 'refresh.enabled') is True
    return [*(line(raw, name) for name in OPTIONS if refresh or not name.startswith('refresh.')),
            *([] if refresh else ['The source refresh is off. glow-up config show refresh lists its settings.'])]


def parsed(key: str, text: str) -> object:
    default, bounds, _ = OPTIONS[key]
    value: object = text
    if not isinstance(default, str):
        try:
            value = json.loads(text)
        except ValueError:
            value = None
    if not refresh_settings.allowed(value, default, bounds):
        raise Problem(f'{key} takes {limits(key)}.')
    return value


def change(settings_path: Path, key: str | None, text: str | None, *, reset: bool) -> list[str]:
    """Set one value, or take it out so that it follows the default again."""
    if key not in OPTIONS:
        raise Problem('Name one setting. glow-up config show lists them.')
    if not reset and text is None:
        raise Problem(f'{key} takes {limits(key)}.')
    *path, leaf = key.split('.')
    with lock(settings_path.parent / 'install.lock'):
        raw = read_settings(settings_path)
        holder = raw
        for part in path:
            if not isinstance(holder.get(part), dict):
                holder[part] = {}
            holder = holder[part]
        if reset:
            holder.pop(leaf, None)
        else:
            holder[leaf] = parsed(key, text)
        told = [line(raw, key)]
        if key.startswith('refresh.'):
            settings = Settings(settings_path, raw)
            config = refresh_settings.RefreshSettings(**raw['refresh'])
            if key == 'refresh.project' and not reset and not settings.project(text):
                raise Problem(f'{text} is no registered project. glow-up project list shows them.')
            if key == 'refresh.enabled' and config.enabled:
                home = installed_home()
                folder = config.folder(home)
                for file, content, mode in refresh_settings.resources(home, folder):
                    atomic_text(file, content, mode)
                told.append(f'Its files are in {folder}. Say in prompt.md and agents/ what to gather, then run {folder}/refresh.sh')
        save_settings(settings_path, raw)
    return told

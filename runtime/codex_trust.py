"""What Glow Up writes in Codex's own settings: trust in registered projects, and hooks switched on."""

import json
import tomllib
from pathlib import Path

from context_store import Project, atomic_text


def trust_keys(projects: list[Project]) -> list[str]:
    # Codex looks a folder up by itself, then by its main checkout, which also covers worktrees and subfolders.
    return list(dict.fromkeys(str(key) for project in projects
                              for key in (*project.roots, *(common.parent for common in project.common_dirs if common.name == '.git'))))


def edited(text: str, table: tuple[str, ...], header: str, line: str, value: object, instead_of: str = '') -> str | None:
    """A TOML text with one value set in a table. None unless it reads back as the old settings with that one change."""
    def wanted(document: dict, path: tuple[str, ...]) -> dict:
        name, *rest = path
        if not rest:
            return {**document, name: value}
        inner = document.get(name, {})
        return {**document, name: wanted(inner if isinstance(inner, dict) else {}, tuple(rest))}

    try:
        after = wanted(tomllib.loads(text), table)
    except tomllib.TOMLDecodeError:
        return None
    text = text.replace(f'\n{instead_of}\n', '\n', 1) if instead_of else text
    gap = ('' if not text or text.endswith('\n') else '\n') + ('\n' if text else '')
    for candidate in (text.replace(f'{header}\n', f'{header}\n{line}\n', 1), f'{text}{gap}{header}\n{line}\n'):
        try:
            if tomllib.loads(candidate) == after:
                return candidate
        except tomllib.TOMLDecodeError:
            continue
    return None


def with_trust(text: str, keys: list[str]) -> tuple[str, list[str], list[str]]:
    """Add `trusted` for each folder Codex holds no decision on. A saved decision is never changed."""
    added: list[str] = []
    skipped: list[str] = []
    for key in keys:
        try:
            projects = tomllib.loads(text).get('projects', {})
        except tomllib.TOMLDecodeError:
            return text, added, [other for other in keys if other not in added]
        entry = projects.get(key) if isinstance(projects, dict) else None
        if isinstance(entry, dict) and 'trust_level' in entry:
            continue
        new = edited(text, ('projects', key, 'trust_level'), f'[projects.{json.dumps(key, ensure_ascii=False)}]', 'trust_level = "trusted"', 'trusted')
        if new:
            text = new
            added.append(key)
        else:
            skipped.append(key)
    return text, added, skipped


def with_hooks_on(text: str) -> tuple[str, bool]:
    """Codex runs hooks once this feature is on. The flag says whether it is."""
    try:
        features = tomllib.loads(text).get('features', {})
    except tomllib.TOMLDecodeError:
        return text, False
    if isinstance(features, dict) and features.get('hooks') is True:
        return text, True
    new = edited(text, ('features', 'hooks'), '[features]', 'hooks = true', True, 'hooks = false' if 'hooks' in features else '')
    return new or text, bool(new)


def save_trust(config: Path, project: Project) -> list[str]:
    """Trust a registered project in Codex, and say what came of it."""
    text = config.read_text(encoding='utf-8') if config.exists() else ''
    new, added, skipped = with_trust(text, trust_keys([project]))
    if added:
        atomic_text(config, new)
    return [*(f'Codex will not stop to ask about trust in {key} (saved in {config}).' for key in added),
            *(f'Codex trust for {key} was not saved: add trust_level = "trusted" under [projects."{key}"] in {config}.' for key in skipped)]

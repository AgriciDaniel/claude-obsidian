"""Shared validation for methodology-mode filing paths."""

from __future__ import annotations

import unicodedata
from pathlib import PurePosixPath
from typing import Any, Mapping


VALID_MODES = ("generic", "lyt", "para", "zettelkasten")
ZETTEL_ID_FORMAT = "YYYYMMDDHHMMSSffffff-UUID4HEX"
DEFAULT_MODE_CONFIG = {
    "schema_version": 1,
    "mode": "generic",
    "configured_at": None,
    "config": {
        "lyt": {
            "moc_folder": "wiki/mocs/",
            "notes_folder": "wiki/notes/",
        },
        "para": {
            "projects_folder": "wiki/projects/",
            "areas_folder": "wiki/areas/",
            "resources_folder": "wiki/resources/",
            "archives_folder": "wiki/archives/",
        },
        "zettelkasten": {
            "id_format": ZETTEL_ID_FORMAT,
            "no_folders": True,
            "root_folder": "wiki/",
        },
        "generic": {
            "sources_folder": "wiki/sources/",
            "entities_folder": "wiki/entities/",
            "concepts_folder": "wiki/concepts/",
            "sessions_folder": "wiki/sessions/",
            "questions_folder": "wiki/questions/",
        },
    },
}

MODE_FOLDER_KEYS = {
    "generic": (
        "sources_folder",
        "entities_folder",
        "concepts_folder",
        "sessions_folder",
        "questions_folder",
    ),
    "lyt": ("moc_folder", "notes_folder"),
    "para": ("projects_folder", "areas_folder", "resources_folder", "archives_folder"),
    "zettelkasten": ("root_folder",),
}

def _has_control(value: str) -> bool:
    return any(unicodedata.category(character).startswith("C") for character in value)


def validate_wiki_folder(value: Any, *, field: str) -> str:
    """Return one canonical trailing-slash folder rooted below ``wiki/``."""

    if (
        not isinstance(value, str)
        or not value.endswith("/")
        or "\\" in value
        or _has_control(value)
    ):
        raise ValueError(f"{field} must be a canonical wiki/ folder")
    raw = value[:-1]
    parsed = PurePosixPath(raw)
    if (
        not raw
        or parsed.is_absolute()
        or parsed.as_posix() != raw
        or not parsed.parts
        or parsed.parts[0] != "wiki"
        or any(part in {"", ".", ".."} for part in parsed.parts)
    ):
        raise ValueError(f"{field} must be a canonical wiki/ folder")
    return value


def validate_mode_folders(document: Mapping[str, Any]) -> None:
    """Validate every built-in methodology folder without rejecting extensions."""

    config = document.get("config")
    if not isinstance(config, Mapping):
        raise ValueError("mode config must contain a configuration object")
    for mode_name, folder_keys in MODE_FOLDER_KEYS.items():
        settings = config.get(mode_name)
        if not isinstance(settings, Mapping):
            raise ValueError(f"mode config section {mode_name!r} must be an object")
        for key in folder_keys:
            validate_wiki_folder(settings.get(key), field=f"config.{mode_name}.{key}")


def validate_wiki_route(value: Any) -> str:
    """Return one canonical Markdown page path contained below ``wiki/``."""

    if (
        not isinstance(value, str)
        or "\\" in value
        or _has_control(value)
        or unicodedata.normalize("NFC", value) != value
    ):
        raise ValueError("routed page must be a canonical wiki Markdown path")
    parsed = PurePosixPath(value)
    if (
        parsed.is_absolute()
        or parsed.as_posix() != value
        or len(parsed.parts) < 2
        or parsed.parts[0] != "wiki"
        or any(part in {"", ".", ".."} for part in parsed.parts)
        or parsed.suffix.lower() != ".md"
    ):
        raise ValueError("routed page must be a canonical wiki Markdown path")
    return value


__all__ = [
    "DEFAULT_MODE_CONFIG",
    "MODE_FOLDER_KEYS",
    "VALID_MODES",
    "ZETTEL_ID_FORMAT",
    "validate_mode_folders",
    "validate_wiki_folder",
    "validate_wiki_route",
]

"""Shared, immutable workspace settings. Only the standard library is needed."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

ROOT = Path(__file__).resolve().parent
DEFAULTS = ROOT / "defaults.json"
LOCAL = ROOT / "workspace.json"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate configuration key: {key}")
        result[key] = value
    return result


def _label(value, key, limit=100):
    if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value.strip()) <= limit:
        raise ValueError(f"{key} needs a label of 1–{limit} printable characters.")
    return value.strip()


def _unique_labels(values, key):
    if not isinstance(values, list) or not values:
        raise ValueError(f"{key} must be a non-empty list.")
    labels = tuple(_label(v, key) for v in values)
    if len({unicodedata.normalize("NFKC", s).casefold() for s in labels}) != len(labels):
        raise ValueError(f"Duplicate labels in {key}.")
    return labels


@dataclass(frozen=True)
class WorkspaceProfile:
    name: str
    accent: str
    staff_port: int
    contracts_port: int
    expiry_days: int
    references: Mapping[str, tuple[tuple[str, str], ...]]
    contract_types: tuple[str, ...]
    document_types: tuple[str, ...]

    @property
    def initials(self):
        words = self.name.split()
        mark = words[0][0] + words[-1][0] if len(words) > 1 else self.name[:2]
        return mark.upper()[:2]

    @classmethod
    def load(cls, path=None, **overrides):
        """Read one complete profile. Supplying a path bypasses process overrides."""
        path = Path(path or os.environ.get("WORKSPACE_CONFIG") or LOCAL)
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} has invalid JSON at line {exc.lineno}, column {exc.colno}.") from exc
        if not isinstance(data, dict):
            raise ValueError("The workspace configuration must be an object.")
        data.update(overrides)
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data):
        expected = set(cls.__annotations__)
        if fields := expected.symmetric_difference(data):
            raise ValueError("Missing or unknown configuration keys: " + ", ".join(sorted(fields)))
        name = _label(data["name"], "name", 60)
        accent = data["accent"]
        if not isinstance(accent, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
            raise ValueError("Use a six-digit hex color for accent, e.g. #2455A5.")
        for key, low, high in [("staff_port", 1024, 65535), ("contracts_port", 1024, 65535),
                               ("expiry_days", 0, 3650)]:
            if type(data[key]) is not int or not low <= data[key] <= high:
                raise ValueError(f"{key} must be an integer between {low} and {high}.")
        if data["staff_port"] == data["contracts_port"]:
            raise ValueError("The two services must use different ports.")
        groups = data["references"]
        if not isinstance(groups, dict) or set(groups) != {"departments", "positions", "locations"}:
            raise ValueError("references requires departments, positions and locations.")
        references = {}
        for group, mapping in groups.items():
            if not isinstance(mapping, dict) or not mapping:
                raise ValueError(f"{group} requires at least one code and label.")
            if any(not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key) for key in mapping):
                raise ValueError(f"Invalid {group} code. Start with a lowercase letter and use a-z, 0-9 or _.")
            labels = _unique_labels(list(mapping.values()), group)
            for code, label in zip(mapping, labels):
                normalized = unicodedata.normalize("NFKC", label).casefold()
                if normalized != code and normalized in mapping:
                    raise ValueError(f"A label in {group} conflicts with another code.")
            references[group] = tuple(zip(mapping, labels))
        return cls(name, accent, data["staff_port"], data["contracts_port"], data["expiry_days"],
                   MappingProxyType(references), _unique_labels(data["contract_types"], "contract_types"),
                   _unique_labels(data["document_types"], "document_types"))

    def to_json(self):
        data = dict(vars(self), references={key: dict(pairs) for key, pairs in self.references.items()})
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    def save(self, destination: Path):
        """Write a new local profile, never overwrite one already in use."""
        with destination.open("x", encoding="utf-8", newline="\n") as out:
            out.write(self.to_json())

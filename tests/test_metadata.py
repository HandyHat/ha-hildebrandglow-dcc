"""Checks on the integration's metadata that hassfest and HACS validate.

These catch, before CI does, the mistakes that have failed validation
before: missing brand icons, a device filter on an action target, and
strings that look like HTML.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import struct

import yaml

from custom_components.hildebrandglow_dcc.const import (
    DOMAIN,
    SERVICE_CATCHUP,
    SERVICE_CLEAR_CACHE,
)

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / DOMAIN


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _strings(value, path: str = ""):
    """Yield every string in a nested translation dict with its path."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _strings(child, f"{path}.{key}" if path else key)
    else:
        yield path, value


def test_manifest() -> None:
    """The manifest has the keys hassfest and HACS expect, in order."""
    manifest = _json(COMPONENT / "manifest.json")
    keys = list(manifest)
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
    assert manifest["domain"] == DOMAIN
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["categories"]
    for category in manifest["categories"]:
        assert re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)?", category)


def test_brand_icons() -> None:
    """The brand folder holds square PNG icons at the sizes HACS looks for."""
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        data = (COMPONENT / "brand" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height = struct.unpack(">II", data[16:24])
        assert (width, height) == (size, size), name


def test_services_yaml() -> None:
    """Every action is described, and targets carry no device filter."""
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    assert set(services) == {SERVICE_CATCHUP, SERVICE_CLEAR_CACHE}
    for name, service in services.items():
        assert "device" not in service.get("target", {}), name


def test_translations() -> None:
    """The English translation matches strings.json, and neither holds HTML."""
    strings = dict(_strings(_json(COMPONENT / "strings.json")))
    english = dict(_strings(_json(COMPONENT / "translations" / "en.json")))
    assert english.keys() == strings.keys()
    for path, value in strings.items():
        # [%key:...] references are resolved into the English translation
        if not value.startswith("[%key:"):
            assert english[path] == value, path
    for path, value in (strings | english).items():
        assert not re.search(r"<[^>]+>", value), path
    services = {path.split(".")[1] for path in strings if path.startswith("services.")}
    assert services == {SERVICE_CATCHUP, SERVICE_CLEAR_CACHE}

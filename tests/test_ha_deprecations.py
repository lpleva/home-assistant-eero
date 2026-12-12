"""Home Assistant 2026.12 deprecations: DeviceInfo is a dataclass, UNDEFINED is Undefined.

On HA 2026.12.2, homeassistant/helpers/device_registry.py:349-368 makes DeviceInfo
a slots dataclass (via_device_id a field defaulting to Undefined) whose
dict-style __setitem__ (:221-227) logs "sets DeviceInfo['via_device_id']; set the
attribute instead" until 2027.12; and homeassistant/helpers/typing.py:33 defines
the sentinel Undefined, with UNDEFINED kept only as a DeprecatedAlias (:49-51)
that logs on each import until 2027.12. The fork's minimum (hacs.json) is
2025.2.0, where DeviceInfo is a TypedDict (a plain dict, no attributes) and
helpers.typing has UNDEFINED but no Undefined, so both old forms stay as
fallbacks, chosen by what the running Home Assistant has, not by its version.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import types
from typing import Any

import pytest

EERO_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "eero"
INIT_SOURCE = EERO_DIR / "__init__.py"
FILES = sorted(EERO_DIR.rglob("*.py"))
TYPING = "homeassistant.helpers.typing"


def load_compat():
    spec = importlib.util.spec_from_file_location(
        "eero_ha_compat", EERO_DIR / "ha_compat.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- via_device_id ---------------------------------------------------------


class _Undefined:
    def __repr__(self) -> str:
        return "Undefined"


UNDEFINED_STANDIN = _Undefined()


@dataclass(eq=False, slots=True)
class DataclassDeviceInfo:
    """DeviceInfo as HA 2026.12 has it: a slots dataclass whose item access is deprecated."""

    identifiers: Any = UNDEFINED_STANDIN
    name: Any = UNDEFINED_STANDIN
    via_device_id: Any = UNDEFINED_STANDIN

    # slots=True leaves no instance dict, so item access is logged to MAPPING_USE

    def __setitem__(self, key: str, value: Any) -> None:
        MAPPING_USE.append(("set", key))
        setattr(self, key, value)

    def __getitem__(self, key: str) -> Any:
        MAPPING_USE.append(("get", key))
        return getattr(self, key)

    def __contains__(self, key: object) -> bool:
        MAPPING_USE.append(("contains", key))
        return True


MAPPING_USE: list[tuple[str, Any]] = []


@pytest.fixture(autouse=True)
def _clear_mapping_use():
    MAPPING_USE.clear()
    yield
    MAPPING_USE.clear()


def test_via_device_id_is_set_as_an_attribute_on_a_dataclass_device_info() -> None:
    info = DataclassDeviceInfo(identifiers={("eero", "client-1")}, name="Chloe iPad")

    load_compat().set_via_device_id(info, "network-device-id")

    assert info.via_device_id == "network-device-id"
    assert MAPPING_USE == []  # no deprecated dict-style access at all
    assert info.identifiers == {("eero", "client-1")}
    assert info.name == "Chloe iPad"


def test_via_device_id_is_set_as_a_key_on_a_typeddict_device_info() -> None:
    """HA 2025.2 (the declared minimum) to 2026.11: DeviceInfo is a TypedDict, a plain dict."""
    info = {"identifiers": {("eero", "client-1")}, "name": "Chloe iPad"}

    load_compat().set_via_device_id(info, "network-device-id")

    assert info == {
        "identifiers": {("eero", "client-1")},
        "name": "Chloe iPad",
        "via_device_id": "network-device-id",
    }


def _device_info_property() -> ast.FunctionDef:
    tree = ast.parse(INIT_SOURCE.read_text())
    (eero_entity,) = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "EeroEntity"
    ]
    (prop,) = [
        node
        for node in eero_entity.body
        if isinstance(node, ast.FunctionDef) and node.name == "device_info"
    ]
    return prop


def test_device_info_never_uses_item_access() -> None:
    """EeroEntity.device_info neither sets nor reads device_info[...]."""
    prop = _device_info_property()
    subscripts = [
        ast.unparse(node)
        for node in ast.walk(prop)
        if isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "device_info"
    ]
    assert subscripts == []


def test_device_info_links_through_set_via_device_id() -> None:
    """The via link is still made, with the network device's registry id, through the helper."""
    prop = _device_info_property()
    calls = [
        ast.unparse(node)
        for node in ast.walk(prop)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "set_via_device_id"
    ]
    assert calls == ["set_via_device_id(device_info, network_device.id)"]


# --- Undefined -------------------------------------------------------------


def _typing_imports(tree: ast.AST) -> list[ast.ImportFrom]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == TYPING
    ]


def _fallback_import_nodes(tree: ast.AST) -> set[int]:
    """ids of ImportFrom nodes inside an 'except ImportError' of a try that imports Undefined."""
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        tries_undefined = any(
            isinstance(stmt, ast.ImportFrom)
            and stmt.module == TYPING
            and [(a.name, a.asname) for a in stmt.names] == [("Undefined", None)]
            for stmt in node.body
        )
        if not tries_undefined:
            continue
        for handler in node.handlers:
            if isinstance(handler.type, ast.Name) and handler.type.id == "ImportError":
                for stmt in handler.body:
                    if isinstance(stmt, ast.ImportFrom):
                        allowed.add(id(stmt))
    return allowed


def test_no_module_imports_the_deprecated_alias_unguarded() -> None:
    """UNDEFINED / UndefinedType only as the fallback after 'Undefined' fails to import."""
    bad = []
    for path in FILES:
        tree = ast.parse(path.read_text())
        allowed = _fallback_import_nodes(tree)
        for node in _typing_imports(tree):
            names = {a.name for a in node.names}
            if names & {"UNDEFINED", "UndefinedType"} and id(node) not in allowed:
                bad.append(f"{path.relative_to(EERO_DIR)}:{node.lineno}")
    assert bad == []


def test_init_prefers_undefined_and_falls_back_to_the_old_alias_under_the_same_name() -> None:
    tree = ast.parse(INIT_SOURCE.read_text())
    tries = [
        node
        for node in tree.body
        if isinstance(node, ast.Try)
        and any(
            isinstance(stmt, ast.ImportFrom) and stmt.module == TYPING
            for stmt in node.body
        )
    ]
    assert len(tries) == 1
    (fallback,) = [
        stmt
        for handler in tries[0].handlers
        for stmt in handler.body
        if isinstance(stmt, ast.ImportFrom) and stmt.module == TYPING
    ]
    assert [(a.name, a.asname) for a in fallback.names] == [("UNDEFINED", "Undefined")]


def _real_name_property(undefined: object):
    tree = ast.parse(INIT_SOURCE.read_text())
    (eero_entity,) = [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "EeroEntity"
    ]
    (name,) = [
        node
        for node in eero_entity.body
        if isinstance(node, ast.FunctionDef) and node.name == "name"
    ]
    name.decorator_list = []
    namespace: dict[str, Any] = {"Undefined": undefined}
    exec(  # noqa: S102 - the fork's own source, not input
        compile(ast.Module(body=[name], type_ignores=[]), str(INIT_SOURCE), "exec"),
        namespace,
    )
    return namespace["name"]


@pytest.mark.parametrize(
    ("description_name", "expected"),
    [(UNDEFINED_STANDIN, None), (None, None), ("Signal", "Signal")],
)
def test_entity_name_resolves_as_before(description_name: object, expected: object) -> None:
    """Unset name gives None (the device name alone); a set name or None passes through."""
    name = _real_name_property(UNDEFINED_STANDIN)
    entity = types.SimpleNamespace(
        entity_description=types.SimpleNamespace(name=description_name)
    )
    assert name(entity) == expected

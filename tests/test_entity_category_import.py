"""EntityCategory comes from homeassistant.const, never through helpers.entity.

Covers the reimplementation of the import part of upstream 1f56e78db. Home
Assistant is removing the re-exports from homeassistant.helpers.entity, and an
import through one breaks the integration when it goes.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "custom_components" / "eero"
FILES = sorted(PACKAGE.rglob("*.py"))


def _imports(tree: ast.AST, name: str) -> list[str | None]:
    """Modules each 'from X import name' in the file names."""
    return [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and any(alias.name == name for alias in node.names)
    ]


def _uses(tree: ast.AST, name: str) -> bool:
    """Whether the file refers to name outside its imports."""
    return any(
        (isinstance(node, ast.Name) and node.id == name)
        or (isinstance(node, ast.Attribute) and node.attr == name)
        for node in ast.walk(tree)
    )


def test_package_found() -> None:
    assert FILES, PACKAGE


def test_entity_category_not_from_helpers_entity() -> None:
    bad = [
        str(path.relative_to(PACKAGE))
        for path in FILES
        if "homeassistant.helpers.entity"
        in _imports(ast.parse(path.read_text()), "EntityCategory")
    ]
    assert bad == []


def test_entity_category_users_import_it_from_const() -> None:
    missing = []
    for path in FILES:
        tree = ast.parse(path.read_text())
        if _uses(tree, "EntityCategory") and _imports(tree, "EntityCategory") != [
            "homeassistant.const"
        ]:
            missing.append(str(path.relative_to(PACKAGE)))
    assert missing == []

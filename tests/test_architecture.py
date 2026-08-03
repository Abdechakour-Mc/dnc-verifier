from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).parents[1] / "src"

PACKAGE_ROOT = SOURCE_ROOT / "verifier"


def _source_files() -> tuple[Path, ...]:
    return tuple(sorted(PACKAGE_ROOT.rglob("*.py")))


def _absolute_import_roots(path: Path) -> set[str]:
    tree = ast.parse(
        path.read_text(encoding="utf-8"),
        filename=str(path),
    )

    roots: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(
                alias.name.split(".", 1)[0]
                for alias in node.names
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module
        ):
            roots.add(
                node.module.split(".", 1)[0]
            )

    return roots


def test_package_has_source_files() -> None:
    assert _source_files(), (
        "no verifier source files were discovered; "
        "the architecture test would pass vacuously"
    )


@pytest.mark.parametrize(
    "path",
    _source_files(),
    ids=lambda path: str(
        path.relative_to(SOURCE_ROOT)
    ),
)
def test_verifier_depends_only_on_the_standard_library(
    path: Path,
) -> None:
    """
    The verifier must stay installable anywhere with zero third-party wheels.

    A black-box referee that pulls in a solver, a numeric stack, or a caller's
    own package can no longer be audited independently of that dependency.
    """

    allowed = sys.stdlib_module_names | {"verifier"}

    external = _absolute_import_roots(path) - allowed

    assert not external, (
        f"{path.relative_to(SOURCE_ROOT)} imports non-stdlib "
        f"package(s): {sorted(external)}"
    )


def test_public_api_is_importable_without_optional_extras() -> None:
    import verifier
    from verifier import api

    for name in api.__all__:
        assert hasattr(api, name), (
            f"verifier.api.__all__ advertises {name!r}, "
            "but the attribute is missing"
        )

    for name in verifier.__all__:
        assert hasattr(verifier, name), (
            f"verifier.__all__ advertises {name!r}, "
            "but the attribute is missing"
        )

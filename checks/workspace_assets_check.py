"""App workspace build manifest resolution."""

import json
from pathlib import Path

import pytest

from web_dash.workspace_assets import workspace_assets


def manifest(root: Path, data: dict[str, object]) -> None:
    (root / ".vite").mkdir()
    (root / ".vite" / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    (root / "assets").mkdir()
    for name in ("workspace.js", "shared.js", "other.js", "shared.css", "workspace.css"):
        (root / "assets" / name).write_text("", encoding="utf-8")


def test_resolves_entry_and_shared_styles_once(tmp_path: Path) -> None:
    manifest(
        tmp_path,
        {
            "src/workspace.ts": {
                "file": "assets/workspace.js",
                "imports": ["shared", "other"],
                "css": ["assets/workspace.css"],
            },
            "shared": {"file": "assets/shared.js", "css": ["assets/shared.css"]},
            "other": {
                "file": "assets/other.js",
                "imports": ["shared", "src/workspace.ts"],
                "css": ["assets/shared.css"],
            },
        },
    )
    assets = workspace_assets(tmp_path)
    assert assets.script == "/mod-web/frontend/assets/workspace.js"
    assert assets.styles == (
        "/mod-web/frontend/assets/shared.css",
        "/mod-web/frontend/assets/workspace.css",
    )


@pytest.mark.parametrize("path", ["assets/../../outside.js", "/etc/passwd", "workspace.js"])
def test_rejects_invalid_asset_paths(tmp_path: Path, path: str) -> None:
    manifest(tmp_path, {"src/workspace.ts": {"file": path}})
    with pytest.raises(ValueError):
        workspace_assets(tmp_path)


def test_missing_entry_fails_explicitly(tmp_path: Path) -> None:
    manifest(tmp_path, {})
    with pytest.raises(ValueError, match="src/workspace.ts"):
        workspace_assets(tmp_path)


def test_rebuild_invalidates_cache_and_missing_dependencies_trigger_fallback(tmp_path: Path) -> None:
    entry = "src/workspace.ts"
    manifest(tmp_path, {entry: {"file": "assets/workspace.js"}})
    assert workspace_assets(tmp_path).script.endswith("/workspace.js")
    rebuilt = {
        entry: {"file": "assets/other.js", "imports": ["shared"]},
        "shared": {"file": "assets/shared.js"},
    }
    (tmp_path / ".vite" / "manifest.json").write_text(json.dumps(rebuilt), encoding="utf-8")
    assert workspace_assets(tmp_path).script.endswith("/other.js")
    (tmp_path / "assets" / "shared.js").unlink()
    with pytest.raises(ValueError, match="shared.js"):
        workspace_assets(tmp_path)


@pytest.mark.parametrize("imports", ["shared", [1], ["missing"]])
def test_rejects_invalid_dependencies(tmp_path: Path, imports: object) -> None:
    manifest(tmp_path, {"src/workspace.ts": {"file": "assets/workspace.js", "imports": imports}})
    with pytest.raises(ValueError):
        workspace_assets(tmp_path)

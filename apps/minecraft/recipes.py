"""The ordered recipe book is authoritative. KubeJS runs a generated projection of it."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from _file import atomic_create_bytes, atomic_write_files, has_linked_component
from apps._app import App
from apps._config_files import ConfigAccessError, ConfigChangedError, config_revision
from apps._recipe_models import (
    SCHEMA_VERSION, AddRecipe, CookingRecipe, DeleteRecipe, ItemRegistry, ItemRegistryState, RecipeAddon, RecipeBook,
    RecipeEdit, RecipeKind, RecipeMutation, RecipeRemoval, RecipeState, RecipeUnificationMode, RemovalFilter, ReplaceRecipe,
    ShapedRecipe, ShapelessRecipe, resource_id,
)

log = logging.getLogger(__name__)
DATA_PATH = Path(".yukibot")
BOOK_PATH = DATA_PATH / "recipes.json"
REGISTRY_PATH = DATA_PATH / "registries/items.json"
SCRIPT_PATH = Path("kubejs/server_scripts/yuki_recipes.js")
_CHANGED = "The recipe book changed. Reload Recipes before saving."

ADDONS = {
    "kubejs-create": RecipeAddon.CREATE,
    "kubejs-immersive-engineering": RecipeAddon.IMMERSIVE_ENGINEERING,
    "kubejs-immersiveengineering": RecipeAddon.IMMERSIVE_ENGINEERING,
}


@dataclass(frozen=True, slots=True)
class RecipeSupport:
    addons: dict[RecipeAddon, str]
    unification_mode: RecipeUnificationMode


class RecipeResult(NamedTuple):
    state: RecipeState
    script_changed: bool


def _filter_payload(rule: RemovalFilter) -> dict[str, str]:
    fields = {
        "id": rule.id, "type": rule.type_id, "mod": rule.mod,
        "output": rule.output.value if rule.output else None,
        "input": rule.input.value if rule.input else None,
    }
    return {key: value for key, value in fields.items() if value is not None}


def _render(entry: RecipeMutation) -> str:
    if isinstance(entry, RecipeRemoval):
        return f"event.remove({json.dumps(_filter_payload(entry.filter), sort_keys=True)})"
    method = "campfireCooking" if entry.kind == RecipeKind.CAMPFIRE_COOKING else entry.kind.value
    args = [json.dumps(entry.output.value)]
    if isinstance(entry, ShapelessRecipe):
        args.append(json.dumps([ingredient.value for ingredient in entry.ingredients]))
    elif isinstance(entry, ShapedRecipe):
        args.extend((json.dumps(entry.pattern), json.dumps({k: v.value for k, v in entry.key.items()}, sort_keys=True)))
    else:
        args.append(json.dumps(entry.ingredient.value))
    expression = f"event.{method}({', '.join(args)})"
    if isinstance(entry, CookingRecipe):
        if entry.experience is not None:
            expression += f".xp({entry.experience})"
        if entry.cooking_time_ticks is not None:
            expression += f".cookingTime({entry.cooking_time_ticks})"
    return expression if entry.id is None else f"{expression}.id({json.dumps(entry.id)})"


def render_script(status: RecipeSupport, book: RecipeBook) -> str:
    addons = "\n".join(f"// - {addon}: {' '.join(name.splitlines())}" for addon, name in status.addons.items())
    lines = "\n".join(f"  {_render(entry)}" for entry in book.mutations)
    return (
        "// Managed by YukiBot. Edit generated recipes through the Recipes tab.\n"
        "// Manual changes in this file may be overwritten.\n"
        f"// AlmostUnified mode: {status.unification_mode.value}\n"
        "// Detected KubeJS recipe addons:\n"
        f"{addons or '// - none detected'}\n\n"
        "ServerEvents.recipes(function(event) {\n"
        f"{lines or '  // YukiBot generated recipe mutations will be written here.'}\n"
        "})\n"
    )


def _removal_descriptor(rule: RemovalFilter) -> str:
    if rule.id:
        return f"recipe/{rule.id}"
    if rule.output:
        return f"output/{rule.output.kind}/{rule.output.id}"
    if rule.input:
        return f"input/{rule.input.kind}/{rule.input.id}"
    if rule.mod:
        return f"mod/{rule.mod}"
    if rule.type_id:
        return f"type/{rule.type_id}"
    raise ValueError("Recipe removal requires a filter.")


def _generate_id(username: str, entry: RecipeMutation, book: RecipeBook) -> str:
    descriptor = f"remove/{_removal_descriptor(entry.filter)}" if isinstance(entry, RecipeRemoval) else entry.output.item
    base = resource_id(f"yukibot:{username.strip().casefold()}/{descriptor.replace(':', '/')}")
    existing = {mutation.id for mutation in book.mutations}
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _apply(book: RecipeBook, edit: RecipeEdit, username: str | None) -> RecipeBook:
    entries = list(book.mutations)
    if not isinstance(edit, AddRecipe) and edit.index >= len(entries):
        raise ValueError("Unknown recipe index.")
    if isinstance(edit, DeleteRecipe):
        del entries[edit.index]
    else:
        if not username:
            raise ValueError("Link a valid Minecraft username to your Discord account before editing recipes.")
        existing_id = entries[edit.index].id if isinstance(edit, ReplaceRecipe) else None
        # The removal filter's target ID is separate from the managed ID of the directive.
        managed_id = existing_id or _generate_id(username, edit.mutation, book)
        entry = edit.mutation.model_copy(update={"id": managed_id})
        if isinstance(edit, ReplaceRecipe):
            entries[edit.index] = entry
        else:
            entries.append(entry)
    return book.model_copy(update={"mutations": tuple(entries)})


def managed_path(directory: Path, relative: Path) -> Path:
    path = directory / relative
    if has_linked_component(directory, path):
        raise ValueError(f"Managed Minecraft files cannot use links: {relative.as_posix()}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Expected a regular Minecraft file: {relative.as_posix()}")
    return path


def existing_path(directory: Path, relative: Path) -> Path:
    current = managed_path(directory, relative)
    if current.exists():
        return current
    legacy = managed_path(directory, Path("yukibot") / relative.relative_to(DATA_PATH))
    return legacy if legacy.exists() else current


def migrate_legacy_data(directory: Path) -> None:
    for relative in (BOOK_PATH, REGISTRY_PATH):
        destination = directory / relative
        legacy = existing_path(directory, relative)
        if legacy == destination:
            continue
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            atomic_create_bytes(destination, legacy.read_bytes())
        except FileExistsError:
            continue
        except OSError as error:
            log.warning("Failed to migrate legacy Minecraft data from %s to %s: %s", legacy, destination, error)
        else:
            log.info("Migrated legacy Minecraft data from %s to %s", legacy, destination)


def read_registry(path: Path) -> ItemRegistry:
    try:
        return ItemRegistry.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise ValueError("Invalid Minecraft item registry JSON. Regenerate the registry on the next start.") from error


def registry_state(app: App) -> ItemRegistryState:
    path = existing_path(app.directory, REGISTRY_PATH)
    return ItemRegistryState(app_name=app.name, snapshot=read_registry(path) if path.exists() else None)


def _source(directory: Path) -> tuple[bytes | None, str]:
    path = existing_path(directory, BOOK_PATH)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = None
    return raw, config_revision(path, raw if raw is not None else b"missing")


def _book(raw: bytes | None) -> RecipeBook:
    if raw is None:
        return RecipeBook(schema_version=SCHEMA_VERSION, mutations=())
    try:
        return RecipeBook.model_validate_json(raw)
    except ValidationError as error:
        raise ValueError("Invalid Minecraft recipe book JSON. Check .yukibot/recipes.json.") from error


def _publish(
    directory: Path, status: RecipeSupport, book: RecipeBook, expected: str, *, write_book: bool,
) -> tuple[str, bool]:
    """Stage only changed files. A managed removal ID, for example, never appears in the script."""
    script = managed_path(directory, SCRIPT_PATH)
    content = render_script(status, book).encode()
    script_changed = not script.exists() or script.read_bytes() != content
    files: dict[Path, bytes] = {}
    revision = expected
    if write_book:
        destination = managed_path(directory, BOOK_PATH)
        raw = (book.model_dump_json(indent=4, exclude_none=True) + "\n").encode()
        files[destination] = raw
        revision = config_revision(destination, raw)
    if script_changed:
        files[script] = content

    def check_source() -> None:
        if _source(directory)[1] != expected:
            raise ConfigChangedError(_CHANGED)

    if files:
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_files(files, before_replace=check_source)
    return revision, script_changed


def sync_script(directory: Path, status: RecipeSupport) -> None:
    """Refresh the generated script at launch, creating a missing book once."""
    raw, revision = _source(directory)
    book = _book(raw)
    try:
        _publish(directory, status, book, revision, write_book=not (directory / BOOK_PATH).exists())
    except OSError as error:
        log.warning("Failed to sync KubeJS recipe script at %s: %s", directory / SCRIPT_PATH, error)


def recipe_state(
    app: App, status: RecipeSupport, *, can_manage: bool, username: str | None, edit: RecipeEdit | None = None,
) -> RecipeResult:
    """Writes run inside the node's instance and pack publication reservations."""
    if edit is not None and not can_manage:
        raise ConfigAccessError("Insufficient permission to edit recipes.")
    raw, revision = _source(app.directory)
    if edit is not None and revision != edit.expected_revision:
        raise ConfigChangedError(_CHANGED)
    book = _book(raw)
    script_changed = False
    if edit is not None:
        updated = _apply(book, edit, username)
        revision, script_changed = _publish(app.directory, status, updated, revision, write_book=updated != book)
        book = updated
    state = RecipeState(
        app_name=app.name, book=book, revision=revision, addons=tuple(status.addons),
        unification_mode=status.unification_mode, can_delete=can_manage,
        can_edit=can_manage and username is not None,
    )
    return RecipeResult(state, script_changed)

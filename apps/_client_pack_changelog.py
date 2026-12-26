"""Compare default client-pack contents and compose the exact release notes."""

from collections import Counter
from collections.abc import Collection

from apps._config import App_Config, ClientPackModSnapshot
from apps._mod_models import ModPackPreview

type _Snapshots = tuple[ClientPackModSnapshot, ...]
type _Sections = dict[str, list[str]]


def _label(mod: ClientPackModSnapshot) -> str:
    return mod.friendly if mod.version is None else f"{mod.friendly} ({mod.version})"


def _update(before: ClientPackModSnapshot, after: ClientPackModSnapshot) -> str:
    changes: list[str] = []
    if before.version != after.version:
        changes.append(f"{before.version or 'unknown'} -> {after.version or 'unknown'}")
    if before.name != after.name:
        changes.append(f"file {before.name} -> {after.name}")
    if before.friendly != after.friendly:
        changes.append(f"name {before.friendly} -> {after.friendly}")
    return f"{after.friendly}: {'; '.join(changes)}"


def _unique_by_friendly(mods: Collection[ClientPackModSnapshot]) -> dict[str, ClientPackModSnapshot]:
    counts = Counter(mod.friendly.casefold() for mod in mods)
    return {mod.friendly.casefold(): mod for mod in mods if counts[mod.friendly.casefold()] == 1}


def _mod_changes(current: _Snapshots, published: _Snapshots, has_published_pack: bool) -> _Sections:
    if not published:
        if not current:
            return {}
        heading = "Current default client pack contents:" if has_published_pack else "Initial client pack contents:"
        return {heading: [_label(mod) for mod in current]}

    added = {mod.name.casefold(): mod for mod in current}
    removed = {mod.name.casefold(): mod for mod in published}
    pairs: list[tuple[ClientPackModSnapshot, ClientPackModSnapshot]] = []
    for key in added.keys() & removed.keys():
        pairs.append((removed.pop(key), added.pop(key)))

    # A version bump often renames the file. Match display names only when unambiguous.
    if added and removed:
        old_names = _unique_by_friendly(removed.values())
        new_names = _unique_by_friendly(added.values())
        for key in old_names.keys() & new_names.keys():
            pairs.append((removed.pop(old_names[key].name.casefold()), added.pop(new_names[key].name.casefold())))

    sections: _Sections = {}
    for heading, mods in (("Added mods:", added), ("Removed mods:", removed)):
        if mods:
            sections[heading] = [_label(mod) for mod in mods.values()]
    updates = [(before, after) for before, after in pairs if before != after]
    if updates:
        updates.sort(key=lambda pair: (pair[1].friendly.casefold(), pair[1].name))
        sections["Updated mods:"] = [_update(before, after) for before, after in updates]
    return sections


def _merge(notes: str, sections: _Sections) -> str:
    """Extend matching sections without treating unrelated manual bullets as generated entries."""
    lines = notes.split("\n") if notes else []
    additions: list[str] = []
    for heading, items in sections.items():
        existing: set[str] = set()
        insert_at: int | None = None
        in_section = False
        for index, raw in enumerate(lines):
            line = raw.strip()
            if line == heading:
                in_section = True
                insert_at = index + 1
            elif in_section and line.startswith("- "):
                existing.add(line)
                insert_at = index + 1
            elif line:
                in_section = False
        bullets = (f"- {item}" for item in items)
        missing = [bullet for bullet in bullets if bullet not in existing]
        if not missing:
            continue
        if insert_at is None:
            additions.append("\n".join((heading, *missing)))
        else:
            lines[insert_at:insert_at] = missing
    return "\n\n".join(filter(None, ("\n".join(lines), *additions)))


def client_pack_changelog(
    cfg: App_Config, current: _Snapshots | None, notes: str, *, include_automatic: bool,
) -> ModPackPreview:
    notes = notes.strip()
    if not include_automatic:
        return ModPackPreview(automation="disabled", changelog=notes)
    sections = {} if current is None else _mod_changes(
        current, cfg.client_pack_published_mods, cfg.client_pack_published_hash is not None,
    )
    if cfg.client_pack_name_changes:
        sections["Updated names lists:"] = list(dict.fromkeys(change.label for change in cfg.client_pack_name_changes))
    if not sections:
        return ModPackPreview(automation="unchanged", changelog=notes)
    return ModPackPreview(automation="available", changelog=_merge(notes, sections))

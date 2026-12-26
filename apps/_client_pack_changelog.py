"""Compare default client-pack contents and compose the exact release notes."""

from collections import Counter
from collections.abc import Collection
from enum import StrEnum

from apps._config import App_Config, ClientPackModSnapshot
from apps._mod_models import ModPackPreview


class _Heading(StrEnum):
    INITIAL = "Initial mods:"
    CURRENT = "Current mods:"
    ADDED = "Added mods:"
    REMOVED = "Removed mods:"
    UPDATED = "Updated mods:"
    NAMES = "Updated name lists:"


# Drafts from the old editor can include pasted automatic sections.
_LEGACY_HEADINGS = {
    "Initial client pack contents:": _Heading.INITIAL,
    "Current default client pack contents:": _Heading.CURRENT,
    "Updated names lists:": _Heading.NAMES,
}

type _Snapshots = tuple[ClientPackModSnapshot, ...]
type _Sections = dict[_Heading, list[str]]


def _distinct_labels(labels: dict[str, str]) -> list[str]:
    """Identify files only when two changes would otherwise look identical."""
    counts = Counter(labels.values())
    return [
        label if counts[label] == 1 else f"{label} — file {name}"
        for name, label in labels.items()
    ]


def _labels(mods: Collection[ClientPackModSnapshot]) -> list[str]:
    return _distinct_labels({
        mod.name: mod.friendly if mod.version is None else f"{mod.friendly} ({mod.version})"
        for mod in mods
    })


def _update(before: ClientPackModSnapshot, after: ClientPackModSnapshot) -> str:
    label = after.friendly
    if before.friendly != after.friendly:
        label = f"{before.friendly} to {after.friendly}"
    changes: list[str] = []
    if before.version != after.version:
        changes.append(f"version {before.version or 'unknown'} to {after.version or 'unknown'}")
    # Mod loaders often encode the version in the filename. Describe that change only once.
    version_only = (
        before.version is not None and after.version is not None and before.version != after.version
        and before.name.replace(before.version, after.version) == after.name
    )
    if before.name != after.name and not version_only:
        changes.append(f"file {before.name} to {after.name}")
    return f"{label} — {', '.join(changes)}" if changes else label


def _unique_by_friendly(mods: Collection[ClientPackModSnapshot]) -> dict[str, ClientPackModSnapshot]:
    counts = Counter(mod.friendly.casefold() for mod in mods)
    return {mod.friendly.casefold(): mod for mod in mods if counts[mod.friendly.casefold()] == 1}


def _mod_changes(current: _Snapshots, published: _Snapshots, has_published_pack: bool) -> _Sections:
    if not published:
        if not current:
            return {}
        heading = _Heading.CURRENT if has_published_pack else _Heading.INITIAL
        return {heading: _labels(current)}

    added: dict[str, ClientPackModSnapshot] = {}
    removed = {mod.name.casefold(): mod for mod in published}
    updates: list[tuple[ClientPackModSnapshot, ClientPackModSnapshot]] = []
    for after in current:
        key = after.name.casefold()
        before = removed.pop(key, None)
        if before is None:
            added[key] = after
        elif before != after:
            updates.append((before, after))

    # A version bump often renames the file. Match display names only when unambiguous.
    if added and removed:
        old_names = _unique_by_friendly(removed.values())
        new_names = _unique_by_friendly(added.values())
        for key in old_names.keys() & new_names.keys():
            before, after = old_names[key], new_names[key]
            del removed[before.name.casefold()], added[after.name.casefold()]
            updates.append((before, after))

    sections: _Sections = {}
    for heading, mods in ((_Heading.ADDED, added), (_Heading.REMOVED, removed)):
        if mods:
            sections[heading] = _labels(mods.values())
    if updates:
        updates.sort(key=lambda pair: (pair[1].friendly.casefold(), pair[1].name))
        sections[_Heading.UPDATED] = _distinct_labels({after.name: _update(before, after) for before, after in updates})
    return sections


def _merge(notes: str, sections: _Sections) -> str:
    """Extend matching sections without treating unrelated manual bullets as generated entries."""
    lines = notes.splitlines()
    additions: list[str] = []
    for heading, items in sections.items():
        existing: set[str] = set()
        insert_at: int | None = None
        in_section = False
        for index, raw in enumerate(lines):
            line = raw.strip()
            if line == heading or _LEGACY_HEADINGS.get(line) == heading:
                in_section = True
                insert_at = index + 1
            elif in_section and line.startswith("- "):
                existing.add(line)
                insert_at = index + 1
            else:
                in_section = False
        # A mod's display name or version can come from multiline third-party metadata.
        bullets = ("- " + " ".join(item.splitlines()) for item in items)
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
        sections[_Heading.NAMES] = list(dict.fromkeys(change.label for change in cfg.client_pack_name_changes))
    if not sections:
        return ModPackPreview(automation="unchanged", changelog=notes)
    return ModPackPreview(automation="available", changelog=_merge(notes, sections))

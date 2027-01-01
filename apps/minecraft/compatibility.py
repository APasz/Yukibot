"""Check an installed server or all legal selections from a Minecraft client pack."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from hashlib import sha256
from itertools import combinations

from apps._install_types import MinecraftLoader
from apps._mod import Mod
from apps._mod_models import ClientPackPolicy, CompatibilityKind, CompatibilityTarget, ModCompatibilityIssue, ModSide
from apps.minecraft.configuration import Minecraft_Config
from apps.minecraft.mod_metadata import DependencyKind, MinecraftModMetadata, ModDependency
from apps.minecraft.version_ranges import Match, match_version

type Declarations = tuple[MinecraftModMetadata, ...]

_FORGE_LOADERS = (MinecraftLoader.FORGE, MinecraftLoader.NEOFORGE)
_LOADER_IDS = {
    MinecraftLoader.FORGE: "forge",
    MinecraftLoader.NEOFORGE: "neoforge",
    MinecraftLoader.FABRIC: "fabricloader",
    MinecraftLoader.LEGACY_FABRIC: "fabricloader",
    MinecraftLoader.QUILT: "quilt_loader",
}


class CompatibilityCheck:
    """Index providers once. A legal selection picks at most one member of each group."""

    def __init__(
        self, cfg: Minecraft_Config, target: CompatibilityTarget, revisions: dict[str, tuple[str, str]],
    ) -> None:
        self.target: CompatibilityTarget = target
        version = cfg.version
        self.loader = MinecraftLoader(version.loader) if version and version.loader else None
        self.runtime = version.model_dump_json() if version else None
        self.builtins: dict[str, str | None] = {"minecraft": version.main if version else None, "java": None}
        if self.loader is not None and self.loader in _LOADER_IDS and version:
            self.builtins[_LOADER_IDS[self.loader]] = version.framework
            if self.loader is MinecraftLoader.QUILT:
                self.builtins["fabricloader"] = None
        self.overrides = frozenset(cfg.compatibility_overrides)
        self.issues: dict[str, ModCompatibilityIssue] = {}
        self._revisions = revisions
        self._groups: dict[str, set[str]] = defaultdict(set)
        self._providers: dict[str, list[tuple[Mod, MinecraftModMetadata]]] = defaultdict(list)

    def _report(
        self, kind: CompatibilityKind, message: str, *mods: Mod,
        without: tuple[Mod, ...] = (), confirmed: bool = True,
    ) -> None:
        present = tuple(sorted({mod.name for mod in mods}))
        absent = tuple(sorted({mod.name for mod in without}))
        for mod in (*mods, *without):
            if mod.name not in self._revisions:
                self._revisions[mod.name] = mod.installation_state()
        revisions = tuple(self._revisions[name] for name in (*present, *absent))
        identity = (self.target, self.runtime, kind, message, present, absent, revisions)
        key = sha256(repr(identity).encode()).hexdigest()
        status = "warning" if not confirmed else "overridden" if key in self.overrides else "blocked"
        self.issues[key] = ModCompatibilityIssue(
            id=key, target=self.target, kind=kind, status=status, message=message, mods=present, without=absent,
        )

    def _together(self, first: Mod, second: Mod) -> bool:
        if first is second or self.target == "server":
            return True
        group = first.cfg.client_pack.choice_group
        return not group or group != second.cfg.client_pack.choice_group

    def _guaranteed(self, owner: Mod, providers: tuple[Mod, ...]) -> bool:
        """A provider is forced by the owner, a required mod, or every choice in one mandatory group."""
        if not providers or self.target == "server":
            return bool(providers)
        names = {mod.name for mod in providers}
        for mod in providers:
            policy = mod.cfg.client_pack
            if mod is owner or policy.policy is ClientPackPolicy.REQUIRED:
                return True
            if policy.choice_group and not policy.allow_none and self._groups[policy.choice_group] <= names:
                return True
        return False

    def _declarations(self, mod: Mod, declared: Declarations) -> Declarations:
        roots = tuple(item for item in declared if not item.nested)
        if not roots:
            self._report("metadata", "No readable mod declaration. Check this file manually.", mod, confirmed=False)
            return ()
        if self.loader is None:
            self._report("loader", "The loader is unknown. Check the server version.", mod, confirmed=False)
            return ()
        loader = self.loader
        if loader is MinecraftLoader.LEGACY_FABRIC:
            loader = MinecraftLoader.FABRIC
        supported = dict.fromkeys(item.loader for item in roots)
        if loader is MinecraftLoader.QUILT and loader not in supported:
            loader = MinecraftLoader.FABRIC
        if loader not in supported:
            ambiguous = loader in _FORGE_LOADERS and not supported.keys().isdisjoint(_FORGE_LOADERS)
            names = ", ".join(item.display_name for item in supported)
            message = f"Declares {names}. The server uses {self.loader.display_name}."
            self._report("loader", message, mod, confirmed=not ambiguous)
            return ()
        sides = (None, ModSide.BOTH, self.target)
        if not any(item.loader is loader and item.side in sides for item in roots):
            return ()
        return tuple(item for item in declared if item.loader is loader and item.side in sides)

    def _dependencies(self, owner: Mod, declaration: MinecraftModMetadata) -> None:
        # A loader can select a different bundled copy and skip this copy's dependencies.
        replacements: tuple[Mod, ...] = ()
        if declaration.nested and declaration.mod_id:
            replacements = tuple(
                mod for mod, item in self._providers[declaration.mod_id]
                if item is not declaration and item.mod_id == declaration.mod_id and self._together(owner, mod)
            )
        if declaration.loader_range:
            loader = ModDependency("forge", DependencyKind.REQUIRED, (declaration.loader_range,))
            self._requirement(owner, declaration, loader, replacements)
        for dependency in declaration.dependencies:
            if dependency.side in (ModSide.BOTH, self.target) and dependency.kind is not DependencyKind.SUGGESTED:
                self._requirement(owner, declaration, dependency, replacements)

    def _requirement(
        self, owner: Mod, declaration: MinecraftModMetadata, dependency: ModDependency, replacements: tuple[Mod, ...],
    ) -> None:
        kind, name = dependency.kind, dependency.mod_id
        ranges = dependency.version_ranges
        source = declaration.mod_id
        conflict = kind in (DependencyKind.INCOMPATIBLE, DependencyKind.DISCOURAGED)
        advisory = kind in (DependencyKind.RECOMMENDED, DependencyKind.DISCOURAGED)
        verb = "recommends" if advisory else "requires"
        label = f"{name} {' or '.join(ranges)}" if ranges and "*" not in ranges else name

        candidates: list[tuple[Mod, str | None]]
        if name in self.builtins:
            candidates = [(owner, self.builtins[name])]
        else:
            candidates = [
                (mod, item.version) for mod, item in self._providers.get(name, ()) if self._together(owner, mod)
            ]
            if kind in (DependencyKind.REQUIRED, DependencyKind.RECOMMENDED):
                providers = tuple(mod for mod, _ in candidates)
                if not self._guaranteed(owner, providers):
                    absent = providers + replacements
                    uncertain = self._guaranteed(owner, absent)
                    reason = "The selection can omit it." if providers else "No provider is active."
                    self._report(
                        "missing", f"{source} {verb} {label}. {reason}", owner,
                        without=providers if uncertain else absent, confirmed=not (advisory or uncertain),
                    )
        if not candidates or (not conflict and (not ranges or "*" in ranges)):
            return

        failed = Match.YES if conflict else Match.NO
        results = [(mod, version, match_version(declaration.loader, version, ranges)) for mod, version in candidates]
        alternatives = replacements + tuple(mod for mod, _, match in results if match is not failed)
        for provider, version, match in results:
            if match is Match.UNKNOWN:
                self._report(
                    "version", f"Cannot verify {label} for {source}. Found {version or 'no version'}.",
                    owner, provider, confirmed=False,
                )
            elif match is failed:
                uncertain = self._guaranteed(owner, alternatives) or provider in alternatives
                message = f"{source} conflicts with {label}." if conflict else f"{source} {verb} {label}. Found {version}."
                if uncertain:
                    message += " Check which provider the loader selects."
                self._report(
                    "conflict" if conflict else "version", message, owner, provider,
                    without=() if uncertain else alternatives, confirmed=not (advisory or uncertain),
                )

    def check(self, mods: Iterable[tuple[Mod, Declarations]]) -> tuple[ModCompatibilityIssue, ...]:
        declarations: list[tuple[Mod, MinecraftModMetadata]] = []
        for mod, declared in mods:
            if self.target == "server":
                if not mod.cfg.placement.enabled:
                    continue
            elif not mod.client_pack_eligible:
                continue
            elif group := mod.cfg.client_pack.choice_group:
                self._groups[group].add(mod.name)
            for item in self._declarations(mod, declared):
                if not item.mod_id:
                    self._report("metadata", "A declaration has no mod ID. Check the file manually.", mod, confirmed=False)
                    continue
                declarations.append((mod, item))
                for name in dict.fromkeys((item.mod_id, *item.provides)):
                    self._providers[name].append((mod, item))

        for name, providers in self._providers.items():
            if len(providers) < 2:
                continue
            # Loaders can deduplicate bundled libraries. Only independent root IDs are definitive.
            roots = (entry for entry in providers if not entry[1].nested)
            for (first, left), (second, right) in combinations(roots, 2):
                if self._together(first, second):
                    self._report("duplicate", f"More than one declaration provides {name}.", first, second,
                                 confirmed=left.mod_id == right.mod_id)
        for mod, item in declarations:
            self._dependencies(mod, item)
        return tuple(self.issues.values())

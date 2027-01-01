"""Check an installed server or all legal selections from a Minecraft client pack."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
from typing import Literal

from apps._install_types import MinecraftLoader
from apps._mod import Mod
from apps._mod_models import ClientPackPolicy, CompatibilityKind, CompatibilityTarget, ModCompatibilityIssue, ModSide
from apps.minecraft.client_dependencies import ClientDependencies, can_share_client_pack
from apps.minecraft.configuration import Minecraft_Config
from apps.minecraft.mod_metadata import DependencyKind, MinecraftModMetadata, ModDependency
from apps.minecraft.substitutes import Substitutes, installation_revision
from apps.minecraft.version_ranges import Match, match_version

type CheckMode = Literal["review", "selection", "options", "edit"]
type Declarations = tuple[MinecraftModMetadata, ...]
type Matches = Sequence[tuple[Mod, str | None, Match]]

_FORGE_LOADERS = (MinecraftLoader.FORGE, MinecraftLoader.NEOFORGE)
_LOADER_IDS = {
    MinecraftLoader.FORGE: "forge",
    MinecraftLoader.NEOFORGE: "neoforge",
    MinecraftLoader.FABRIC: "fabricloader",
    MinecraftLoader.LEGACY_FABRIC: "fabricloader",
    MinecraftLoader.QUILT: "quilt_loader",
}
_RUNTIME_IDS = frozenset(("java", "minecraft", *_LOADER_IDS.values()))


@dataclass(frozen=True, slots=True)
class _Requirement:
    """Check these matches once all required client files are known."""
    owner: Mod
    declaration: MinecraftModMetadata
    dependency: ModDependency
    replacements: tuple[Mod, ...]
    matches: Matches
    linked: bool


class CompatibilityCheck:
    """Index providers once. A legal selection picks at most one member of each group."""

    def __init__(
        self, cfg: Minecraft_Config, target: CompatibilityTarget, revisions: dict[str, tuple[str, str]],
        *, mode: CheckMode = "review",
    ) -> None:
        self.target: CompatibilityTarget = target
        version = cfg.version
        self.loader = MinecraftLoader(version.loader) if version and version.loader in MinecraftLoader else None
        self.runtime = version.model_dump_json() if version else None
        java = str(cfg.java_major) if target == "server" and cfg.java_major is not None else None
        if java:
            self.runtime = f"{self.runtime}:java={java}:{cfg.java_revision}"
        self.builtins: dict[str, str | None] = {"minecraft": version.main if version else None, "java": java}
        if self.loader is not None and self.loader in _LOADER_IDS and version:
            self.builtins[_LOADER_IDS[self.loader]] = version.framework
            if self.loader is MinecraftLoader.QUILT:
                self.builtins["fabricloader"] = None
        self.overrides = frozenset(cfg.compatibility_overrides)
        self.issues: dict[str, ModCompatibilityIssue] = {}
        self.dependencies = ClientDependencies()
        self.substitutes = Substitutes(
            target, self.runtime, cfg.dependency_substitutes, revisions, collect=mode in ("options", "edit"),
        )
        self._mode: CheckMode = mode
        self._report_issues = mode in ("review", "edit")
        self._reviews: list[_Requirement] = []
        self._required: set[str] = set()
        self._revisions = revisions
        self._groups: dict[str, set[str]] = defaultdict(set)
        self._providers: dict[str, list[tuple[Mod, MinecraftModMetadata]]] = defaultdict(list)

    @property
    def confirmed_issues(self) -> set[str]:
        return {issue.id for issue in self.issues.values() if issue.status != "warning"}

    @property
    def blocker(self) -> str | None:
        for issue in self.issues.values():
            if issue.status == "blocked":
                action = "start the server" if self.target == "server" else "publish the client pack"
                return f"Cannot {action}. {issue.message} Review compatibility in Mods."
        return None

    def _report(
        self, kind: CompatibilityKind, message: str, *mods: Mod,
        without: tuple[Mod, ...] = (), confirmed: bool = True,
    ) -> None:
        if not self._report_issues:
            return
        present = tuple(sorted({mod.name for mod in mods}))
        if len(present) > 1 and self.dependencies.mutually_exclusive(present):
            return
        absent = tuple(sorted({mod.name for mod in without}))
        for mod in (*mods, *without):
            installation_revision(mod, self._revisions)
        revisions = tuple(self._revisions[name] for name in (*present, *absent))
        identity = (self.target, self.runtime, kind, message, present, absent, revisions)
        key = sha256(repr(identity).encode()).hexdigest()
        status = "warning" if not confirmed else "overridden" if key in self.overrides else "blocked"
        self.issues[key] = ModCompatibilityIssue(
            id=key, target=self.target, kind=kind, status=status, message=message, mods=present, without=absent,
        )

    def _together(self, first: Mod, second: Mod) -> bool:
        return self.target == "server" or can_share_client_pack(first, second)

    def _guaranteed(self, owner: Mod, providers: tuple[Mod, ...], *, linked: bool = False) -> bool:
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
        return linked and (
            not names.isdisjoint(self._required) or not names.isdisjoint(self.dependencies.required_files((owner.name,)))
        )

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
        if self._mode != "options" and declaration.nested and declaration.mod_id:
            replacements = tuple(
                mod for mod, item in self._providers[declaration.mod_id]
                if item is not declaration and item.mod_id == declaration.mod_id and self._together(owner, mod)
            )
        if declaration.loader_range and self._report_issues:
            loader = ModDependency("forge", DependencyKind.REQUIRED, (declaration.loader_range,))
            self._requirement(owner, declaration, loader, replacements)
        for dependency in declaration.dependencies:
            if not self._report_issues and dependency.kind is not DependencyKind.REQUIRED:
                continue
            if dependency.side in (ModSide.BOTH, self.target) and dependency.kind is not DependencyKind.SUGGESTED:
                self._requirement(owner, declaration, dependency, replacements)

    def _link_provider(self, owner: Mod, results: Matches) -> bool:
        """Only a sole provider or a unique fallback makes automatic selection safe."""
        providers = {mod.name: mod for mod, _, match in results if match is Match.YES}
        if not providers:
            providers = {mod.name: mod for mod, _, match in results if match is Match.UNKNOWN}
        if not providers or self._guaranteed(owner, tuple(providers.values())):
            return False
        if len(providers) == 1:
            self.dependencies.requires[owner.name].add(next(iter(providers)))
            return True
        defaults = [
            mod.name for mod in providers.values()
            if mod.cfg.client_pack.default_choice or mod.cfg.client_pack.default_selected
        ]
        if len(defaults) != 1:
            return False
        default, = defaults
        self.dependencies.providers[owner.name].append((default, *sorted(providers.keys() - {default})))
        return True

    def _requirement(
        self, owner: Mod, declaration: MinecraftModMetadata, dependency: ModDependency, replacements: tuple[Mod, ...],
    ) -> None:
        kind, name = dependency.kind, dependency.mod_id
        ranges = dependency.version_ranges
        if name in self.builtins:
            if not self._report_issues:
                return
            version = self.builtins[name]
            results = [(owner, version, match_version(declaration.loader, version, ranges, major_only=name == "java"))]
        else:
            results = [
                (mod, item.version, match_version(declaration.loader, item.version, ranges))
                for mod, item in self._providers.get(name, ()) if self._together(owner, mod)
            ]
        linked = False
        if kind is DependencyKind.REQUIRED and name not in self.builtins:
            substitute = None
            if (
                declaration.mod_id and name not in _RUNTIME_IDS
                and (self.substitutes.collect or owner.name in self.substitutes.owners)
            ):
                substitute = self.substitutes.resolve(
                    owner, declaration.mod_id, dependency, confirmed=any(match is Match.YES for _, _, match in results),
                )
            if self._mode == "options":
                return
            candidates = results
            if substitute is not None:
                # Only this requirement uses the approval. Keep other copies visible for version warnings.
                candidates = [(substitute, None, Match.YES)]
                results = [result for result in results if result[0] is not substitute] + candidates
            if self.target == "client" and (substitute is not None or not replacements):
                linked = self._link_provider(owner, candidates)
        if not self._report_issues:
            return
        if results and kind in (DependencyKind.REQUIRED, DependencyKind.RECOMMENDED, DependencyKind.OPTIONAL):
            if all(match is Match.YES for _, _, match in results) and (
                linked or kind is DependencyKind.OPTIONAL or self._guaranteed(owner, tuple(mod for mod, _, _ in results))
            ):
                return
        self._reviews.append(_Requirement(owner, declaration, dependency, replacements, results, linked))

    def _review(self, review: _Requirement) -> None:
        owner, dependency = review.owner, review.dependency
        kind, name = dependency.kind, dependency.mod_id
        source = review.declaration.mod_id
        ranges = dependency.version_ranges
        replacements, results = review.replacements, review.matches
        conflict = kind in (DependencyKind.INCOMPATIBLE, DependencyKind.DISCOURAGED)
        advisory = kind in (DependencyKind.RECOMMENDED, DependencyKind.DISCOURAGED)
        verb = "recommends" if advisory else "requires"
        label = f"{name} {' or '.join(ranges)}" if ranges and "*" not in ranges else name

        if not review.linked and kind in (DependencyKind.REQUIRED, DependencyKind.RECOMMENDED):
            providers = tuple(mod for mod, _, _ in results)
            if not self._guaranteed(owner, providers, linked=True):
                absent = providers + replacements
                uncertain = self._guaranteed(owner, absent, linked=True)
                reason = "The selection can omit it." if providers else "No provider is active."
                self._report(
                    "missing", f"{source} {verb} {label}. {reason}", owner,
                    without=providers if uncertain else absent, confirmed=not (advisory or uncertain),
                )
        if not results or (not conflict and (not ranges or "*" in ranges)):
            return

        failed = Match.YES if conflict else Match.NO
        alternatives = replacements + tuple(mod for mod, _, match in results if match is not failed)
        for provider, version, match in results:
            if match is Match.UNKNOWN:
                self._report(
                    "version", f"Cannot verify {label} for {source}. Found {version or 'no version'}.",
                    owner, provider, confirmed=False,
                )
            elif match is failed:
                if review.linked and not any(self._together(provider, other) for other in alternatives):
                    continue
                uncertain = review.linked or provider in alternatives or self._guaranteed(owner, alternatives, linked=True)
                message = f"{source} conflicts with {label}." if conflict else f"{source} {verb} {label}. Found {version}."
                if uncertain:
                    message += " Check which provider the loader selects."
                self._report(
                    "conflict" if conflict else "version", message, owner, provider,
                    without=() if uncertain else alternatives, confirmed=not (advisory or uncertain),
                )

    def check(self, mods: Iterable[tuple[Mod, Declarations]]) -> None:
        declarations: list[tuple[Mod, MinecraftModMetadata]] = []
        for mod, declared in mods:
            if self.target == "server":
                if not mod.cfg.placement.enabled:
                    continue
            elif not mod.client_pack_eligible:
                continue
            elif mod.cfg.client_pack.policy is ClientPackPolicy.REQUIRED:
                self._required.add(mod.name)
            elif group := mod.cfg.client_pack.choice_group:
                self._groups[group].add(mod.name)
                self.dependencies.groups[mod.name] = group
            for item in self._declarations(mod, declared):
                if not item.mod_id:
                    self._report("metadata", "A declaration has no mod ID. Check the file manually.", mod, confirmed=False)
                    continue
                if self.substitutes.collect or self.substitutes.saved:
                    self.substitutes.providers[mod.name] = mod
                declarations.append((mod, item))
                for name in dict.fromkeys((item.mod_id, *item.provides)):
                    self._providers[name].append((mod, item))

        for mod, item in declarations:
            self._dependencies(mod, item)
        if not self._report_issues:
            return
        self._required = self.dependencies.required_files(self._required)
        for review in self._reviews:
            self._review(review)
        self._reviews.clear()
        for name, providers in self._providers.items():
            if len(providers) < 2:
                continue
            # Loaders can deduplicate bundled libraries. Only independent root IDs are definitive.
            roots = (entry for entry in providers if not entry[1].nested)
            for (first, left), (second, right) in combinations(roots, 2):
                if self._together(first, second):
                    self._report("duplicate", f"More than one declaration provides {name}.", first, second,
                                 confirmed=left.mod_id == right.mod_id)

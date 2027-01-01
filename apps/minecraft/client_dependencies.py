"""Resolve Minecraft client choices without changing the player's preferences."""

from collections import defaultdict
from collections.abc import Iterable, Mapping

from _mod_ops import ClientPackValidationError
from apps._mod import Mod
from apps._mod_models import ClientPackPolicy
from apps._mod_workspace import ModPackSelection

type Edges = Mapping[str, Iterable[str]]


def can_share_client_pack(first: Mod, second: Mod) -> bool:
    """Only distinct members of the same alternative group exclude each other."""
    group = first.cfg.client_pack.choice_group
    return first is second or not group or group != second.cfg.client_pack.choice_group


def _reachable(roots: Iterable[str], edges: Edges) -> set[str]:
    """Visit each reachable file once, including circular dependencies."""
    pending = list(roots)
    visited = set(pending)
    while pending:
        for name in edges.get(pending.pop(), ()):
            if name not in visited:
                pending.append(name)
                visited.add(name)
    return visited


def _locks(selected: set[str], choices: set[str], edges: Edges) -> dict[str, tuple[str, ...]]:
    locks: dict[str, list[str]] = defaultdict(list)
    for owner in sorted(selected):
        for name in edges.get(owner, ()):
            locks[name].append(owner)

    # Only a cycle with no outside requester needs an editable entry point.
    reachable = _reachable(selected.difference(locks), edges)
    for name in sorted(choices.intersection(selected) - reachable):
        if name in reachable:
            continue
        children = _reachable((name,), edges)
        if _reachable((name,), locks) <= children:
            del locks[name]
            reachable.update(children)
    return {name: tuple(owners) for name, owners in locks.items()}


class ClientDependencies:
    """Keep unconditional requirements separate from choices with a fallback provider."""

    def __init__(self) -> None:
        self.requires: dict[str, set[str]] = defaultdict(set)
        self.providers: dict[str, list[tuple[str, ...]]] = defaultdict(list)
        self.groups: dict[str, str] = {}

    def required_files(self, roots: Iterable[str]) -> set[str]:
        return _reachable(roots, self.requires)

    def _claim(self, names: set[str], forced: dict[str, str]) -> None:
        for name in sorted(names.intersection(self.groups)):
            group = self.groups[name]
            if (other := forced.setdefault(group, name)) != name:
                raise ClientPackValidationError(f"{group} cannot include both {other} and {name}.")

    def mutually_exclusive(self, names: Iterable[str]) -> bool:
        """Check whether the named files force incompatible alternatives."""
        if not self.groups:
            return False
        required = self.required_files(names)
        forced: dict[str, str] = {}
        try:
            self._claim(required, forced)
        except ClientPackValidationError:
            return True
        return any(
            all(self.groups.get(name) in forced and name not in required for name in providers)
            for owner in required for providers in self.providers.get(owner, ())
        )

    def _expand(self, preferred: set[str], edges: Edges) -> set[str]:
        if not self.groups:
            return _reachable(preferred, edges)

        # Resolve controlling groups first. Displaced choices must release their dependencies.
        selected = _reachable(preferred.difference(self.groups), edges)
        forced: dict[str, str] = {}
        self._claim(selected, forced)
        pending = {
            self.groups[name]: _reachable((name,), edges) for name in preferred.intersection(self.groups)
            if self.groups[name] not in forced
        }
        while pending:
            controlled = {
                self.groups[name] for group, files in pending.items() for name in files
                if name in self.groups and self.groups[name] != group
            }
            # A cycle needs one stable starting choice.
            for group in sorted(pending.keys() - controlled) or [min(pending)]:
                files = pending[group]
                self._claim(files, forced)
                selected.update(files)
            for group in pending.keys() & forced.keys():
                del pending[group]
        return selected

    def _resolve(self, preferred: set[str]) -> tuple[set[str], Edges]:
        if not self.providers:
            return self._expand(preferred, self.requires), self.requires

        # A stricter requirement can replace a preference before we choose a fallback.
        try:
            selected = self._expand(preferred, self.requires)
        except ClientPackValidationError:
            # A fallback can still displace the conflicting alternative. Validate the final graph below.
            selected = self.required_files(preferred.difference(self.groups))
            forced = {self.groups[name] for name in selected.intersection(self.groups)}
            selected.update(name for name in preferred.intersection(self.groups) if self.groups[name] not in forced)
        edges = self.requires.copy()
        for owner, requirements in self.providers.items():
            files = set(self.requires.get(owner, ()))
            for providers in requirements:
                files.add(next((name for name in providers if name in selected), providers[0]))
            edges[owner] = files
        return self._expand(preferred, edges), edges

    def _allows_switch(self, owners: Iterable[str], active: str, candidate: str) -> bool:
        for owner in owners:
            if active in self.requires.get(owner, ()):
                return False
            for providers in self.providers.get(owner, ()):
                if active in providers and candidate not in providers:
                    return False
        return True

    def _affected(self, displaced: set[str]) -> tuple[set[str], set[str]]:
        """Find choices that can affect a group and groups that need a full recheck."""
        parents: dict[str, set[str]] = defaultdict(set)
        for owner, dependencies in self.requires.items():
            for name in dependencies:
                parents[name].add(owner)
        roots = set(self.groups)
        owners = self.requires.keys() | self.providers.keys()
        # Restoring a displaced mod can reactivate its dependencies in any group.
        coupled = set(self.groups.values()) if owners & displaced else {
            self.groups[name] for name in owners.intersection(self.groups)
        }
        for owner, requirements in self.providers.items():
            for providers in requirements:
                groups = {self.groups.get(name) for name in providers}
                if len(groups) > 1:
                    coupled.update(group for group in groups if group is not None)
                if None in groups:
                    roots.update(providers)
                for name in providers:
                    parents[name].add(owner)
        return _reachable(roots, parents), coupled

    def _unavailable(
        self, preferred: set[str], selected: set[str], locks: Mapping[str, tuple[str, ...]],
    ) -> dict[str, str]:
        if not self.groups:
            return {}
        affected, coupled = self._affected(preferred - selected)
        # Switching leaf providers in an isolated group cannot affect other choices.
        active = {self.groups[name]: name for name in selected.intersection(self.groups)}
        unavailable: dict[str, str] = {}
        candidates = affected.difference(self.groups)
        for name, group in self.groups.items():
            if name in selected:
                continue
            if group in coupled:
                candidates.add(name)
            elif (previous := active.get(group)) and previous in locks:
                if not self._allows_switch(locks[previous], previous, name):
                    unavailable[name] = f"{group} requires {previous}."

        roots = preferred.intersection(affected)
        current = {self.groups[name]: name for name in roots.intersection(self.groups)}
        for name in candidates - selected:
            candidate = roots.copy()
            if (group := self.groups.get(name)) and group in current:
                candidate.remove(current[group])
            candidate.add(name)
            try:
                resolved, _ = self._resolve(candidate)
            except ClientPackValidationError as error:
                unavailable[name] = str(error)
            else:
                if group and name not in resolved:
                    required = next(other for other in resolved if self.groups.get(other) == group)
                    unavailable[name] = f"{group} requires {required}."
        return unavailable

    def resolve(self, mods: Iterable[Mod], *, preview: bool = False) -> ModPackSelection:
        required: set[str] = set()
        choices: set[str] = set()
        for mod in mods:
            if mod.cfg.client_pack.policy is ClientPackPolicy.REQUIRED:
                required.add(mod.name)
            else:
                choices.add(mod.name)
        preferred = required | choices
        selected, edges = self._resolve(preferred)
        locks = _locks(selected, choices, edges) if preview else {}
        return ModPackSelection(
            selected=tuple(sorted(selected - required)),
            required_by=locks,
            unavailable=self._unavailable(preferred, selected, locks) if preview else {},
        )

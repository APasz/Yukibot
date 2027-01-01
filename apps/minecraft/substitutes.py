"""Review and apply instance-specific fallbacks for required mod dependencies."""

from collections.abc import Iterator
from hashlib import sha256

from apps._mod import Mod
from apps._mod_models import CompatibilityTarget, ModRequirement, ModSubstitute
from apps._mod_workspace import ModSubstituteEdit, ModSubstituteOption
from apps.minecraft.client_dependencies import can_share_client_pack
from apps.minecraft.mod_metadata import ModDependency


def installation_revision(mod: Mod, revisions: dict[str, tuple[str, str]]) -> tuple[str, str]:
    if mod.name not in revisions:
        revisions[mod.name] = mod.installation_state()
    return revisions[mod.name]


class Substitutes:
    """Keep approval and provider availability separate. An installed match takes priority."""

    def __init__(
        self, target: CompatibilityTarget, runtime: str | None, saved: tuple[ModSubstitute, ...],
        revisions: dict[str, tuple[str, str]], *, collect: bool,
    ) -> None:
        self.target: CompatibilityTarget = target
        self.runtime = runtime
        self.saved = {rule.requirement: rule for rule in saved if rule.requirement.target == target}
        self.providers: dict[str, Mod] = {}
        self.owners = {req.owner for req in self.saved}
        self.collect = collect
        self._revisions = revisions
        self._confirmed: dict[ModRequirement, bool] = {}
        self._valid: set[ModRequirement] = set()

    @property
    def expired_count(self) -> int:
        return len(self.saved) - len(self._valid)

    @property
    def active(self) -> tuple[str, ...]:
        return tuple(sorted(self.saved[req].revision for req in self._valid if not self._confirmed[req]))

    def _eligible(self, req: ModRequirement, provider: str) -> bool:
        if provider == req.owner or provider not in self.providers:
            return False
        return self.target == "server" or can_share_client_pack(self.providers[req.owner], self.providers[provider])

    def _revision(self, req: ModRequirement, provider: str) -> str:
        revisions = tuple(installation_revision(self.providers[name], self._revisions) for name in (req.owner, provider))
        identity = (self.runtime, req.model_dump_json(), provider, revisions)
        return sha256(repr(identity).encode()).hexdigest()

    def resolve(self, owner: Mod, source: str, dependency: ModDependency, *, confirmed: bool) -> Mod | None:
        req = ModRequirement(
            target=self.target, owner=owner.name, source=source, dependency=dependency.mod_id, ranges=dependency.version_ranges,
        )
        self._confirmed[req] = confirmed
        rule = self.saved.get(req)
        if not rule or not self._eligible(req, rule.provider) or rule.revision != self._revision(req, rule.provider):
            return None
        self._valid.add(req)
        return None if confirmed else self.providers[rule.provider]

    def options(self) -> Iterator[ModSubstituteOption]:
        for req, confirmed in self._confirmed.items():
            rule = self.saved.get(req)
            status = None
            if rule:
                status = ("standby" if confirmed else "active") if req in self._valid else "expired"
            yield ModSubstituteOption(requirement=req, provider=rule.provider if rule else None, status=status)
        for req, rule in self.saved.items():
            if req not in self._confirmed:
                yield ModSubstituteOption(requirement=req, provider=rule.provider, status="unavailable")

    def apply(self, edit: ModSubstituteEdit) -> bool:
        """Stage an edit in this review only. Untouched approvals retain their original revision."""
        req, provider = edit.requirement, edit.provider
        if provider is None:
            if req not in self.saved:
                raise ValueError("This substitute is no longer saved. Refresh the mod list.")
            del self.saved[req]
            self._valid.discard(req)
        else:
            if req not in self._confirmed or not self._eligible(req, provider):
                raise ValueError("Select a required dependency and an available substitute JAR.")
            rule = ModSubstitute(requirement=req, provider=provider, revision=self._revision(req, provider))
            if rule == self.saved.get(req):
                return False
            self.saved[req] = rule
            self._valid.add(req)
        return True

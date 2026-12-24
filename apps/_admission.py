"""Start admission rules and reservations, independent of lifecycle orchestration."""

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import config
from _errors import require_type
from apps._app import App, AppPortClaim, NetworkProtocol
from apps._config import App_Config

type ManagedApp = App[App_Config]


class AppStartBlockerKind(enum.StrEnum):
    PLATFORM = "platform"
    ALREADY_RUNNING = "already_running"
    UPDATING = "updating"
    UPDATE_REQUIRED = "update_required"
    SAME_SCOPE = "same_scope"
    NETWORK_PORT = "network_port"
    CPU_POINTS = "cpu_points"
    RAM_POINTS = "ram_points"


@dataclass(frozen=True, slots=True)
class AppStartBlocker:
    kind: AppStartBlockerKind
    message: str
    blocking_app_name: str | None = None
    blocking_app_friendly: str | None = None
    requested_port_claim: AppPortClaim | None = None
    blocking_port_claim: AppPortClaim | None = None
    required_points: int | None = None
    available_points: int | None = None


@dataclass(frozen=True, slots=True)
class AppPortConflict:
    blocking_app: ManagedApp
    requested_claim: AppPortClaim
    blocking_claim: AppPortClaim


@dataclass(frozen=True, slots=True)
class AppAdmissionSummary:
    capacity: config.NodeCapacityProfile
    usage: config.ResourcePointSet
    running: tuple[ManagedApp, ...]
    blocked_ids: tuple[str, ...]


class AppAdmission:
    """Own pending starts and port reservations, and evaluate node admission rules."""

    def __init__(
        self,
        apps: Mapping[str, ManagedApp],
        *,
        capacity: Callable[[], config.NodeCapacityProfile],
        node_name: str,
    ) -> None:
        self.apps = apps
        self.pending_names: set[str] = set()
        self.reserved_port_claims: dict[str, tuple[AppPortClaim, ...]] = {}
        self._capacity = capacity
        self.node_name = node_name

    def _start_admission_apps(
        self, *, exclude_name: str | None = None
    ) -> tuple[ManagedApp, ...]:
        pending_names = self.pending_names
        excluded_key = (
            exclude_name.casefold() if isinstance(exclude_name, str) else None
        )
        return tuple(
            sorted(
                (
                    app
                    for app in self.apps.values()
                    if (excluded_key is None or app.name.casefold() != excluded_key)
                    and (app.check_running() or app.name.casefold() in pending_names)
                ),
                key=lambda item: item.name.casefold(),
            )
        )

    def running_scope_conflict(self, app: ManagedApp) -> ManagedApp | None:
        return self._scope_conflict(
            app, self._start_admission_apps(exclude_name=app.name)
        )

    @staticmethod
    def _scope_conflict(
        app: ManagedApp, active_apps: Sequence[ManagedApp]
    ) -> ManagedApp | None:
        return next(
            (active for active in active_apps if active.scope == app.scope), None
        )

    @staticmethod
    def _listening_port_claims(app: ManagedApp) -> tuple[AppPortClaim, ...]:
        claims = app.listening_port_claims
        require_type(claims, tuple, f"{app.name} listening port claims must be a tuple.")

        claims_by_endpoint: dict[tuple[NetworkProtocol, int], AppPortClaim] = {}
        for claim in claims:
            require_type(claim, AppPortClaim, f"{app.name} listening port claims must contain AppPortClaim values.")
            existing_claim = claims_by_endpoint.get(claim.endpoint)
            if existing_claim is not None:
                raise ValueError(
                    f"{app.name} declares {claim.display_name} more than once "
                    f"({existing_claim.purpose}, {claim.purpose})."
                )
            claims_by_endpoint[claim.endpoint] = claim
        return claims

    def claim_listening_ports(self, app: ManagedApp) -> None:
        claims = self._listening_port_claims(app)
        if port_conflict := self._listening_port_conflict_for_claims(app, claims):
            raise RuntimeError(
                self._network_port_start_blocker(app, port_conflict).message
            )
        self.reserved_port_claims[app.name.casefold()] = claims

    def release_listening_ports(self, app: ManagedApp) -> None:
        self.reserved_port_claims.pop(app.name.casefold(), None)

    def _active_listening_port_claims(
        self, app: ManagedApp
    ) -> tuple[AppPortClaim, ...]:
        claims = self.reserved_port_claims.get(app.name.casefold())
        return self._listening_port_claims(app) if claims is None else claims

    @staticmethod
    def _network_port_start_blocker(
        app: ManagedApp, port_conflict: AppPortConflict
    ) -> AppStartBlocker:
        return AppStartBlocker(
            kind=AppStartBlockerKind.NETWORK_PORT,
            message=(
                f"Cannot start {app.friendly}; {port_conflict.requested_claim.display_name} is already reserved "
                f"by {port_conflict.blocking_app.friendly} for {port_conflict.blocking_claim.purpose}."
            ),
            blocking_app_name=port_conflict.blocking_app.name,
            blocking_app_friendly=port_conflict.blocking_app.friendly,
            requested_port_claim=port_conflict.requested_claim,
            blocking_port_claim=port_conflict.blocking_claim,
        )

    def _listening_port_conflict_for_claims(
        self,
        app: ManagedApp,
        requested_claims: tuple[AppPortClaim, ...],
        *,
        other_apps: Sequence[ManagedApp] | None = None,
    ) -> AppPortConflict | None:
        if not requested_claims:
            return None

        active_apps = (
            self._start_admission_apps(exclude_name=app.name)
            if other_apps is None
            else other_apps
        )
        requested_name = app.name.casefold()
        for active_app in active_apps:
            if active_app.name.casefold() == requested_name:
                continue
            active_claims_by_endpoint = {
                claim.endpoint: claim
                for claim in self._active_listening_port_claims(active_app)
            }
            for requested_claim in requested_claims:
                blocking_claim = active_claims_by_endpoint.get(requested_claim.endpoint)
                if blocking_claim is not None:
                    return AppPortConflict(
                        blocking_app=active_app,
                        requested_claim=requested_claim,
                        blocking_claim=blocking_claim,
                    )
        return None

    def listening_port_conflict(
        self,
        app: ManagedApp,
        *,
        other_apps: Sequence[ManagedApp] | None = None,
    ) -> AppPortConflict | None:
        return self._listening_port_conflict_for_claims(
            app,
            self._listening_port_claims(app),
            other_apps=other_apps,
        )

    def _resource_point_usage(
        self, apps: Sequence[ManagedApp]
    ) -> config.ResourcePointSet:
        pending_names = self.pending_names
        cpu_points = 0
        ram_points = 0
        for app in apps:
            resource_points = app.cfg.resource_points
            points = (
                resource_points.startup_points
                if app.name.casefold() in pending_names
                else resource_points.running
            )
            cpu_points += points.cpu_points
            ram_points += points.ram_points
        return config.ResourcePointSet(cpu_points=cpu_points, ram_points=ram_points)

    def active_resource_point_usage(self) -> config.ResourcePointSet:
        return self._resource_point_usage(self._start_admission_apps())

    def summary(self) -> AppAdmissionSummary:
        """Evaluate telemetry against one set of process readings and capacity limits."""
        capacity = self._capacity()
        running: list[ManagedApp] = []
        stopped: list[ManagedApp] = []
        active: list[ManagedApp] = []
        for app in sorted(
            self.apps.values(), key=lambda item: item.friendly.casefold()
        ):
            if app.check_running():
                running.append(app)
                active.append(app)
            else:
                stopped.append(app)
                if app.name.casefold() in self.pending_names:
                    active.append(app)
        usage = self._resource_point_usage(active)
        blocked: list[str] = []
        for app in stopped:
            others, points = active, usage
            if app.name.casefold() in self.pending_names:
                # A pending start must not compete against its own reservations.
                others = [other for other in active if other is not app]
                points = self._resource_point_usage(others)
            if app.platform_support_error() or self._start_conflict(
                app, others, capacity, points
            ):
                blocked.append(app.name)
        return AppAdmissionSummary(capacity, usage, tuple(running), tuple(blocked))

    def capacity_conflict(self, app: ManagedApp) -> AppStartBlocker | None:
        active_apps = self._start_admission_apps(exclude_name=app.name)
        return self._capacity_conflict(
            app, self._capacity(), self._resource_point_usage(active_apps)
        )

    def _capacity_conflict(
        self,
        app: ManagedApp,
        capacity: config.NodeCapacityProfile,
        active_points: config.ResourcePointSet,
    ) -> AppStartBlocker | None:
        required_points = app.cfg.resource_points.startup_points
        budgets = (
            (
                AppStartBlockerKind.CPU_POINTS,
                "CPU",
                required_points.cpu_points,
                capacity.cpu_points_available - active_points.cpu_points,
            ),
            (
                AppStartBlockerKind.RAM_POINTS,
                "RAM",
                required_points.ram_points,
                capacity.ram_points_available - active_points.ram_points,
            ),
        )
        for kind, label, required, available in budgets:
            if required > available:
                return AppStartBlocker(
                    kind=kind,
                    message=(
                        f"Cannot start {app.friendly}; node `{self.node_name}` has insufficient {label} points "
                        f"(required {required}, available {max(0, available)})."
                    ),
                    required_points=required,
                    available_points=max(0, available),
                )
        return None

    def start_blocker(
        self,
        app: ManagedApp,
        *,
        include_current_activity: bool = True,
    ) -> AppStartBlocker | None:
        if error := app.platform_support_error():
            return AppStartBlocker(kind=AppStartBlockerKind.PLATFORM, message=error)
        pending_names = self.pending_names
        if include_current_activity and (
            app.check_running() or app.name.casefold() in pending_names
        ):
            return AppStartBlocker(
                kind=AppStartBlockerKind.ALREADY_RUNNING,
                message=f"{app.friendly} is already running.",
            )
        active_apps = self._start_admission_apps(exclude_name=app.name)
        return self._start_conflict(app, active_apps)

    def _start_conflict(
        self,
        app: ManagedApp,
        active_apps: Sequence[ManagedApp],
        capacity: config.NodeCapacityProfile | None = None,
        usage: config.ResourcePointSet | None = None,
    ) -> AppStartBlocker | None:
        if app.update_in_progress:
            return AppStartBlocker(
                kind=AppStartBlockerKind.UPDATING,
                message=f"Cannot start {app.friendly} while it is updating or verifying.",
            )
        if app.update_guard.required:
            return AppStartBlocker(
                kind=AppStartBlockerKind.UPDATE_REQUIRED,
                message=f"Cannot start {app.friendly} after an incomplete installation. Run Update successfully first.",
            )
        if blocked_by := self._scope_conflict(app, active_apps):
            return AppStartBlocker(
                kind=AppStartBlockerKind.SAME_SCOPE,
                message=(
                    f"Cannot start {app.friendly}; {blocked_by.friendly} is already running for scope `{app.scope}`."
                ),
                blocking_app_name=blocked_by.name,
                blocking_app_friendly=blocked_by.friendly,
            )
        if port_conflict := self.listening_port_conflict(app, other_apps=active_apps):
            return self._network_port_start_blocker(app, port_conflict)
        return self._capacity_conflict(
            app,
            capacity if capacity is not None else self._capacity(),
            usage if usage is not None else self._resource_point_usage(active_apps),
        )

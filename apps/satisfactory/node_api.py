"""Project shared blueprint storage for the current node actor."""

import errno
import logging
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException
from pydantic import ValidationError

from _audit import audit_log
from _file import InsufficientDiskSpaceError
from _utils import Utilities
from apps._app import App
from apps._blueprint_files import AppBlueprintEntry, AppBlueprintFileType, BlueprintUploadPair, blueprint_file_key
from apps._blueprint_icons import BlueprintIcon
from apps._blueprint_models import NodeBlueprintEntry, NodeBlueprintFileEntry, NodeBlueprintList, NodeBlueprintMutationResult
from apps.satisfactory import Satisfactory
from apps.satisfactory.blueprints import BlueprintChangedError, BlueprintPermissionError, BlueprintSource

log = logging.getLogger(__name__)


@contextmanager
def blueprint_errors() -> Generator[None]:
    """Keep storage paths and ownership data out of error responses."""
    try:
        yield
    except FileNotFoundError:
        raise HTTPException(404, "Blueprint file not found.") from None
    except FileExistsError:
        raise HTTPException(409, "A blueprint file with this name already exists.") from None
    except BlueprintChangedError:
        raise HTTPException(412, "Blueprint changed. Review the updated files before deleting.") from None
    except BlueprintPermissionError as error:
        raise HTTPException(403, str(error)) from None
    except InsufficientDiskSpaceError as error:
        raise HTTPException(507, str(error)) from None
    except (OSError, RuntimeError, ValidationError) as error:
        if isinstance(error, OSError):
            if error.errno == errno.ENAMETOOLONG:
                raise HTTPException(400, "A blueprint filename or session name is too long.") from None
            if error.errno == errno.ENOSPC:
                raise HTTPException(507, "Insufficient disk space for this blueprint.") from None
        log.exception("Blueprint storage error")
        raise HTTPException(503, "Blueprint storage is unavailable.") from None
    except ValueError as error:
        raise HTTPException(400, str(error)) from None


def require_satisfactory(app: App) -> Satisfactory:
    if not isinstance(app, Satisfactory):
        raise HTTPException(409, f"{app.friendly} does not support Satisfactory blueprints.")
    return app


@dataclass(slots=True)
class _ActorView:
    """Evaluate rights and cache uploader names for one response only."""

    actor: int
    sudo: bool
    display_name: Callable[[int], str]
    _names: dict[int, str] = field(default_factory=dict, init=False)

    def _file[T: NodeBlueprintFileEntry](
        self, model: type[T], file: AppBlueprintEntry, **module: str | bool | BlueprintIcon | NodeBlueprintFileEntry | None,
    ) -> T:
        owner = file.uploaded_by_user_id
        if owner is not None and owner not in self._names:
            self._names[owner] = self.display_name(owner)
        return model(
            id=file.id, label=file.label, relative_path=file.relative_path, size_bytes=file.size_bytes,
            size_text=Utilities.humanise_bytes(file.size_bytes),
            modified_at=file.modified_at.isoformat(timespec="milliseconds"),
            uploaded_by_display_name=self._names[owner] if owner is not None else None,
            uploaded_by_you=owner == self.actor,
            ownership_conflict=file.ownership_conflict, can_delete=file.can_delete(self.actor, sudo=self.sudo),
            **module,
        )

    def entry(self, blueprint: AppBlueprintEntry) -> NodeBlueprintEntry:
        config = blueprint.config_file
        return self._file(
            NodeBlueprintEntry, blueprint, session_name=blueprint.session_name, revision=blueprint.revision,
            icon=config.icon if config else None, delete_requires_sudo=blueprint.delete_requires_sudo,
            config_file=self._file(NodeBlueprintFileEntry, config) if config else None,
        )


@dataclass(frozen=True, slots=True)
class SatisfactoryBlueprintService:
    node_name: Callable[[], str]
    can_sudo: Callable[[int], bool]
    display_name_for_user: Callable[[int], str]

    def _view(self, actor: int) -> _ActorView:
        return _ActorView(actor, self.can_sudo(actor), self.display_name_for_user)

    def build_list(self, *, app: App, actor_user_id: int) -> NodeBlueprintList:
        game = require_satisfactory(app)
        with blueprint_errors():
            files = game.list_blueprint_files()
        if not files:
            return self._catalogue(game, ())
        view = self._view(actor_user_id)
        return self._catalogue(game, tuple(view.entry(file) for file in files))

    def build_empty_list(self, *, app: App) -> NodeBlueprintList:
        return self._catalogue(require_satisfactory(app), ())

    def _catalogue(self, game: Satisfactory, entries: tuple[NodeBlueprintEntry, ...]) -> NodeBlueprintList:
        return NodeBlueprintList(
            app_name=game.name, app_friendly=game.friendly, node=self.node_name(),
            blueprints=entries, default_session_name=game.default_blueprint_session_name,
        )

    def upload(
        self, app: Satisfactory, pair: BlueprintUploadPair, source: BlueprintSource, config: BlueprintSource | None,
        *, session_name: str, actor_user_id: int,
    ) -> NodeBlueprintMutationResult:
        view = self._view(actor_user_id)
        with blueprint_errors():
            uploaded = app.blueprints.upload(pair, source, config, actor_user_id=actor_user_id, session_name=session_name)
        node = self.node_name()
        audit_log(
            "blueprint.file_uploaded", actor_user_id=actor_user_id, node_name=node, app_name=app.name,
            blueprint_id=uploaded.id, session_name=session_name,
        )
        detail = f" with config `{pair.config_filename}`" if pair.config_filename else ""
        return NodeBlueprintMutationResult(
            app_name=app.name, app_friendly=app.friendly, node=node,
            message=f"Uploaded blueprint `{uploaded.label}`{detail} for {app.friendly}.",
            blueprint=view.entry(uploaded),
        )

    def delete_file(
        self, *, app: App, blueprint_id: str, actor_user_id: int, revision: str | None = None,
    ) -> NodeBlueprintMutationResult:
        game = require_satisfactory(app)
        view = self._view(actor_user_id)
        with blueprint_errors():
            deleted = game.delete_blueprint_file(
                file_id=blueprint_id, actor_user_id=actor_user_id, actor_is_sudo=view.sudo, revision=revision,
            )
        node = self.node_name()
        audit_log(
            "blueprint.file_deleted", actor_user_id=actor_user_id, node_name=node, app_name=game.name,
            blueprint_id=blueprint_id,
        )
        name = blueprint_id.partition("/")[2]
        _, kind = blueprint_file_key(name)
        if kind is AppBlueprintFileType.CONFIG:
            detail = f"config `{name}`"
        else:
            detail = f"`{name}`" + (" and its matching config" if deleted.config_file else "")
        return NodeBlueprintMutationResult(
            app_name=game.name, app_friendly=game.friendly, node=node,
            message=f"Deleted blueprint {detail} from {game.friendly}.",
            blueprint=view.entry(deleted),
        )

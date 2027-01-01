"""Saved Minecraft installation identity and server settings."""

import re

from pydantic import NonNegativeInt, field_validator, model_validator

from apps._config import App_Config, AppVersion, normalise_app_version, normalise_optional_text
from apps._install_types import MINECRAFT_LOADERS, InstallableLoader, MinecraftHeapGiB, MinecraftJava, MinecraftLoader
from apps._launcher_models import CurseForgeModMetadata
from apps._mod_models import CompatibilityId, ModSubstitute, require_unique_dependencies

VERSION_PATTERN = re.compile(r"\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9_.-]+)?")


def normalise_version(raw: object) -> str | None:
    text = normalise_optional_text(raw)
    if text is None:
        return None
    if VERSION_PATTERN.fullmatch(text) is None:
        raise ValueError(f"invalid Minecraft version {text!r}")
    return text


class Minecraft_Config(App_Config):
    # Older vanilla installations can have manually replaced launch scripts.
    managed_vanilla: bool = False
    managed_install: bool = False
    max_heap_gib: MinecraftHeapGiB | None = None
    java_major: MinecraftJava | None = None
    # Returning to a previous Java version must not revive its server approvals.
    java_revision: NonNegativeInt = 0
    relay_advancements: bool = True
    pack_author: str = "Yukibot"
    compatibility_overrides: tuple[CompatibilityId, ...] = ()
    dependency_substitutes: tuple[ModSubstitute, ...] = ()
    client_pack_published_substitutes: tuple[CompatibilityId, ...] = ()
    client_pack_curseforge_files: tuple[CurseForgeModMetadata, ...] = ()

    @field_validator("dependency_substitutes")
    @classmethod
    def validate_substitutes(cls, rules: tuple[ModSubstitute, ...]) -> tuple[ModSubstitute, ...]:
        require_unique_dependencies(rule.requirement for rule in rules)
        return rules

    @model_validator(mode="after")
    def validate_managed_runtime(self) -> "Minecraft_Config":
        if self.managed_install:
            if self.version is None or not self.version.loader:
                raise ValueError("Managed Minecraft installations require a game version and loader.")
            if self.version.loader != MinecraftLoader.VANILLA and not self.version.framework:
                raise ValueError("Managed modded servers require a loader version.")
        return self

    @property
    def managed_properties(self) -> bool:
        return self.managed_install or self.managed_vanilla

    @property
    def managed_modded(self) -> bool:
        return self.managed_install and self.version is not None and self.version.loader != MinecraftLoader.VANILLA

    def invalidate_pack_for_version(self, version: AppVersion | None) -> None:
        """The published pack hash includes the game version and loader build."""
        if self.client_pack_published_hash is not None and version != self.version:
            self.client_pack_content_dirty = True

    @property
    def update_loader(self) -> InstallableLoader | None:
        """Leave older instances usable if their release leaves the supported list."""
        version = self.version
        if not self.managed_modded or version is None or not version.framework:
            return None
        for loader, support in MINECRAFT_LOADERS.get(version.semantic_main, {}).items():
            if loader == version.loader and support.version_key(version.framework) is not None:
                return loader
        return None

    @field_validator("pack_author", mode="before")
    @classmethod
    def validate_pack_author(cls, raw: object) -> str:
        author = normalise_optional_text(raw)
        if author is None:
            raise ValueError("Minecraft pack author must not be empty")
        return author

    @field_validator("version", mode="before")
    def validate_version(cls, raw: object) -> AppVersion | None:
        version: AppVersion | None = normalise_app_version(raw)
        if version is None:
            return None
        return cls._normalise_runtime_version(version)

    @classmethod
    def _normalise_runtime_version(cls, version: AppVersion) -> AppVersion:
        main: str | None = normalise_version(version.main)
        if main is None:
            raise ValueError("Minecraft version must define a main version.")
        loader: str | None = version.loader
        if loader is not None:
            loader = MinecraftLoader(loader).value
        return AppVersion(
            main=main,
            build=version.build,
            framework=normalise_optional_text(version.framework),
            loader=loader,
        )

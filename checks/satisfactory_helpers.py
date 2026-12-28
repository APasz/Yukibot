"""Simulated Satisfactory server bridge for adapter and save checks."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from apps.satisfactory import (
    SatisfactoryAdvancedGameSettingsSnapshot,
    SatisfactoryNetworkQuality,
    SatisfactorySaveHeader,
    SatisfactoryServerOptionsSnapshot,
    SatisfactoryServerState,
    SatisfactorySessionEnumerationSnapshot,
    SatisfactorySessionSaveSnapshot,
    SatisfactorySettingsSnapshot,
)


class SatisfactoryBridgeStub:
    def __init__(self) -> None:
        self.snapshot = SatisfactorySettingsSnapshot(
            auto_load_session_name="SERVER-SESSION",
            server_options=SatisfactoryServerOptionsSnapshot(
                auto_pause=False,
                auto_save_on_disconnect=True,
                autosave_interval_seconds=300,
                send_gameplay_data=True,
                network_quality=SatisfactoryNetworkQuality.MEDIUM,
            ),
            advanced_game_settings=SatisfactoryAdvancedGameSettingsSnapshot(
                creative_mode_enabled=True,
                no_power=False,
                give_all_tiers=True,
                unlock_all_research_schematics=False,
                set_game_phase=2,
            ),
        )
        self.state = SatisfactoryServerState(
            active_session_name="SERVER-SESSION",
            auto_load_session_name="SERVER-SESSION",
            num_connected_players=2,
            player_limit=8,
            tech_tier=3,
            active_schematic="Schematic_3-2",
            is_game_running=True,
            total_game_duration=172800,
        )
        self.applied: list[SatisfactorySettingsSnapshot] = []
        self.commands: list[str] = []
        self.saved_games: list[str] = []
        self.deleted_save_names: list[str] = []
        self.uploaded_save_names: list[str] = []
        self.shutdown_count = 0
        self.sessions = SatisfactorySessionEnumerationSnapshot(
            sessions=(
                SatisfactorySessionSaveSnapshot(
                    session_name="SERVER-SESSION",
                    save_headers=(
                        SatisfactorySaveHeader(
                            save_name="SERVER-SESSION_autosave_0.sav",
                            session_name="SERVER-SESSION",
                            save_date_time=datetime(2026, 6, 20, 12, 0, 0, tzinfo=timezone.utc),
                        ),
                    ),
                ),
            ),
            current_session_index=0,
        )

    async def read_settings(self) -> SatisfactorySettingsSnapshot:
        return self.snapshot.model_copy(deep=True)

    async def apply_settings(self, settings: SatisfactorySettingsSnapshot) -> None:
        self.applied.append(settings.model_copy(deep=True))
        self.snapshot.auto_load_session_name = settings.auto_load_session_name
        self.snapshot.server_options = settings.server_options.model_copy()
        self.snapshot.advanced_game_settings = self.snapshot.advanced_game_settings.model_copy(
            update=settings.advanced_game_settings.rules(),
        )

    async def query_server_state(self) -> SatisfactoryServerState:
        return self.state.model_copy(deep=True)

    async def enumerate_sessions(self) -> SatisfactorySessionEnumerationSnapshot:
        return self.sessions.model_copy(deep=True)

    async def run_command(self, command: str) -> str:
        self.commands.append(command)
        return f"ran {command}"

    async def save_game(self, save_name: str) -> str:
        self.saved_games.append(save_name)
        return f"saved {save_name}"

    async def delete_save_file(self, save_name: str) -> str:
        self.deleted_save_names.append(save_name)
        remaining_sessions: list[SatisfactorySessionSaveSnapshot] = []
        for session in self.sessions.sessions:
            remaining_headers = tuple(header for header in session.save_headers if header.save_name != save_name)
            remaining_sessions.append(
                SatisfactorySessionSaveSnapshot(session_name=session.session_name, save_headers=remaining_headers)
            )
        self.sessions = SatisfactorySessionEnumerationSnapshot(
            sessions=tuple(session for session in remaining_sessions if session.save_headers),
            current_session_index=0 if remaining_sessions else None,
        )
        return f"deleted {save_name}"

    async def download_save_game(self, save_name: str) -> bytes:
        return f"save:{save_name}".encode("utf-8")

    async def upload_save_game(self, *, save_name: str, source_path: Path) -> str:
        self.uploaded_save_names.append(save_name)
        upload_bytes = source_path.read_bytes()
        self.sessions = SatisfactorySessionEnumerationSnapshot(
            sessions=(
                *self.sessions.sessions,
                SatisfactorySessionSaveSnapshot(
                    session_name="UPLOADED-SESSION",
                    save_headers=(
                        SatisfactorySaveHeader(
                            save_name=save_name,
                            session_name="UPLOADED-SESSION",
                            save_date_time=datetime(2026, 6, 21, 12, 0, 0, tzinfo=timezone.utc),
                        ),
                    ),
                ),
            ),
            current_session_index=0,
        )
        return f"uploaded {save_name}:{len(upload_bytes)}"

    async def shutdown(self) -> str:
        self.shutdown_count += 1
        return "shutdown requested"

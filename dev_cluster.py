#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import gettempdir
from time import monotonic, sleep
from typing import IO

import psutil
import requests

from _authority import AUTHORITY_HEALTH_PATH, AuthorityClient, AuthorityHealth, write_json_object
from _json_data import decode_json, is_dict, is_integer
from bot_profiles import BotProfileName as ClusterMember
from env_files import ENV_FILE_VARIABLE, environment_file_path, load_dotenv_values
from file_locking import exclusive_file_lock
from restart_state import DEV_CLUSTER_RESTART_ENV, DEV_CLUSTER_RESTART_EXIT_CODE

_STOP_TIMEOUT_SECONDS = 10.0
_KILL_TIMEOUT_SECONDS = 5.0
_STOP_POLL_SECONDS = 0.1
_AUTHORITY_WAIT_SECONDS = 5.0
_AUTHORITY_POLL_SECONDS = 0.1
_TERMINAL_WIDTH = 88
_STATE_DIRECTORY = Path(gettempdir()) / "yukibot-dev-cluster"
_DEFAULT_BIND_HOST = "127.0.0.1"
_DEFAULT_PORTAL_PORT = 3180
_DEFAULT_AUTHORITY_PORT = 8081
_DEFAULT_YUKI_NODE_API_PORT = 8082
_DEFAULT_ERIN_NODE_API_PORT = 8083
_DEFAULT_REINA_NODE_API_PORT = 8084


@dataclass(frozen=True, slots=True)
class ClusterPorts:
    bind_host: str = _DEFAULT_BIND_HOST
    portal_port: int = _DEFAULT_PORTAL_PORT
    authority_port: int = _DEFAULT_AUTHORITY_PORT
    yuki_node_api_port: int = _DEFAULT_YUKI_NODE_API_PORT
    erin_node_api_port: int = _DEFAULT_ERIN_NODE_API_PORT
    reina_node_api_port: int = _DEFAULT_REINA_NODE_API_PORT

    @property
    def portal_base_url(self) -> str:
        return f"http://{self.bind_host}:{self.portal_port}"

    @property
    def authority_base_url(self) -> str:
        return f"http://{self.bind_host}:{self.authority_port}"

    def node_api_port(self, member: ClusterMember) -> int:
        if member is ClusterMember.YUKI:
            return self.yuki_node_api_port
        if member is ClusterMember.ERIN:
            return self.erin_node_api_port
        if member is ClusterMember.REINA:
            return self.reina_node_api_port
        raise ValueError(f"{member.value} does not expose a dedicated node API port.")

    def node_api_base_url(self, member: ClusterMember) -> str:
        return f"http://{self.bind_host}:{self.node_api_port(member)}"


@dataclass(frozen=True, slots=True)
class ClusterSettings:
    env_file: Path | None
    ports: ClusterPorts
    authority_token: str = field(repr=False)
    yuki_token: str = field(repr=False)
    erin_token: str = field(repr=False)
    yuki_started_channel: str | None = None
    erin_started_channel: str | None = None
    reina_token: str | None = field(default=None, repr=False)
    reina_started_channel: str | None = None

    def __post_init__(self) -> None:
        bindings = (
            ("portal", self.ports.portal_port),
            ("authority", self.ports.authority_port),
            *((member.value, self.ports.node_api_port(member)) for member in self.members if member.has_discord_bot),
        )
        used_ports: dict[int, str] = {}
        for label, port in bindings:
            previous = used_ports.get(port)
            if previous is not None:
                raise ValueError(f"Dev cluster services {previous} and {label} must not share port {port}.")
            used_ports[port] = label

    @property
    def members(self) -> tuple[ClusterMember, ...]:
        return tuple(
            member for member in ClusterMember if member is not ClusterMember.REINA or self.reina_token is not None
        )

    def bot_token(self, member: ClusterMember) -> str:
        if member is ClusterMember.YUKI:
            return self.yuki_token
        if member is ClusterMember.ERIN:
            return self.erin_token
        if member is ClusterMember.REINA:
            if self.reina_token is None:
                raise ValueError(f"The Reina bot token must be set in {member.token_environment_variables[0]}.")
            return self.reina_token
        raise ValueError(f"{member.value} does not run a Discord bot.")

    def started_channel(self, member: ClusterMember) -> str | None:
        if member is ClusterMember.YUKI:
            return self.yuki_started_channel
        if member is ClusterMember.ERIN:
            return self.erin_started_channel
        if member is ClusterMember.REINA:
            return self.reina_started_channel
        return None


@dataclass(frozen=True, slots=True)
class RunningProcess:
    record: ClusterProcessRecord
    env: dict[str, str] = field(repr=False)
    process: subprocess.Popen[str]
    output_thread: threading.Thread


@dataclass(frozen=True, slots=True)
class ClusterProcessRecord:
    member: ClusterMember
    pid: int
    created_at: float

    @classmethod
    def capture(cls, member: ClusterMember, pid: int) -> ClusterProcessRecord:
        return cls(member, pid, psutil.Process(pid).create_time())

    def is_running(self) -> bool:
        """A recycled PID must never identify a previous cluster member."""
        try:
            process = psutil.Process(self.pid)
            return (
                process.create_time() == self.created_at
                and process.status() != psutil.STATUS_ZOMBIE
                and (not hasattr(os, "getpgid") or os.getpgid(self.pid) == self.pid)
            )
        except (psutil.NoSuchProcess, ProcessLookupError):
            return False

    def to_json(self) -> dict[str, object]:
        return {"member": self.member.value, "pid": self.pid, "created_at": self.created_at}

    @classmethod
    def from_json(cls, payload: object) -> "ClusterProcessRecord":
        if not is_dict(payload):
            raise ValueError("Process record must be a JSON object.")
        raw_member = payload.get("member")
        raw_pid = payload.get("pid")
        if not isinstance(raw_member, str):
            raise ValueError("Process record member must be a string.")
        if not is_integer(raw_pid) or raw_pid <= 0:
            raise ValueError("Process record pid must be a positive integer.")
        created_at = payload.get("created_at")
        if not isinstance(created_at, float) or not math.isfinite(created_at) or created_at <= 0:
            raise ValueError("Process record requires a positive creation timestamp.")
        return cls(member=ClusterMember(raw_member), pid=raw_pid, created_at=created_at)


def merged_environment(*, env_file: Path | None) -> dict[str, str]:
    env = load_dotenv_values(env_file)
    env.update(os.environ)
    return env


def _env_port(env: Mapping[str, str], name: str, default: int) -> int:
    raw_value = env.get(name)
    if raw_value is None or not raw_value.strip():
        return default
    try:
        value = int(raw_value.strip())
    except ValueError as xcp:
        raise ValueError(f"{name} must be an integer port.") from xcp
    if value < 1 or value > 65535:
        raise ValueError(f"{name} must be between 1 and 65535.")
    return value


def _optional_env_value(env: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = env.get(name)
        if value is None:
            continue
        stripped = value.strip()
        if stripped:
            return stripped
    return None


def _required_env_value(env: Mapping[str, str], *, names: tuple[str, ...], label: str) -> str:
    value = _optional_env_value(env, *names)
    if value is None:
        expected = ", ".join(names)
        raise ValueError(f"{label} must be set in the environment or selected env file ({expected}).")
    return value


def settings_from_environment(*, env: Mapping[str, str], env_file: Path | None) -> ClusterSettings:
    bind_host = _optional_env_value(env, "DEV_CLUSTER_BIND_HOST") or _DEFAULT_BIND_HOST
    ports = ClusterPorts(
        bind_host=bind_host,
        portal_port=_env_port(env, "DEV_CLUSTER_PORTAL_PORT", _DEFAULT_PORTAL_PORT),
        authority_port=_env_port(env, "DEV_CLUSTER_AUTHORITY_PORT", _DEFAULT_AUTHORITY_PORT),
        yuki_node_api_port=_env_port(env, "DEV_CLUSTER_YUKI_NODE_API_PORT", _DEFAULT_YUKI_NODE_API_PORT),
        erin_node_api_port=_env_port(env, "DEV_CLUSTER_ERIN_NODE_API_PORT", _DEFAULT_ERIN_NODE_API_PORT),
        reina_node_api_port=_env_port(env, "DEV_CLUSTER_REINA_NODE_API_PORT", _DEFAULT_REINA_NODE_API_PORT),
    )
    return ClusterSettings(
        env_file=env_file,
        ports=ports,
        authority_token=_required_env_value(
            env,
            names=("DATA_AUTHORITY_TOKEN",),
            label="The shared authority token",
        ),
        yuki_token=_required_env_value(
            env,
            names=ClusterMember.YUKI.token_environment_variables,
            label="The Yuki bot token",
        ),
        erin_token=_required_env_value(
            env,
            names=ClusterMember.ERIN.token_environment_variables,
            label="The Erin bot token",
        ),
        yuki_started_channel=_optional_env_value(env, *ClusterMember.YUKI.started_channel_environment_variables),
        erin_started_channel=_optional_env_value(env, *ClusterMember.ERIN.started_channel_environment_variables),
        reina_token=_optional_env_value(env, *ClusterMember.REINA.token_environment_variables),
        reina_started_channel=_optional_env_value(env, *ClusterMember.REINA.started_channel_environment_variables),
    )


def build_process_environment(
    *,
    base_env: Mapping[str, str],
    settings: ClusterSettings,
    member: ClusterMember,
) -> dict[str, str]:
    env = dict(base_env)
    # The launcher has already merged the selected file and applied member overrides.
    env[ENV_FILE_VARIABLE] = ""
    env[DEV_CLUSTER_RESTART_ENV] = "1"
    env["DEV_CLUSTER_NODE_LINKS_JSON"] = json.dumps(
        [
            {
                "node_name": bot_member.value,
                "label": bot_member.value.title(),
                "node_api_public_base_url": settings.ports.node_api_base_url(bot_member),
            }
            for bot_member in settings.members
            if bot_member.has_discord_bot
        ]
    )
    env["BOT_PROFILE"] = member.value
    env["NODE_NAME"] = member.value
    env["INDEV"] = "true"
    env["PUBLIC_BASE_URL"] = settings.ports.portal_base_url
    env["MOD_WEB_PUBLIC_BASE_URL"] = settings.ports.portal_base_url
    env["MOD_WEB_BIND_HOST"] = settings.ports.bind_host
    env["MOD_WEB_PORT"] = str(settings.ports.portal_port)
    env["DATA_AUTHORITY_HOST"] = settings.ports.authority_base_url
    env["DATA_AUTHORITY_PORT"] = ""
    env["DATA_AUTHORITY_TOKEN"] = settings.authority_token

    is_authority = member is ClusterMember.YUKI
    env["DATA_AUTHORITY_BIND_HOST"] = settings.ports.bind_host if is_authority else ""
    env["DATA_AUTHORITY_BIND_PORT"] = str(settings.ports.authority_port) if is_authority else ""
    env["STARTED_CHANNEL"] = settings.started_channel(member) or ""

    if member.has_discord_bot:
        env["BOT_TOKEN"] = settings.bot_token(member)
        env["NODE_API_BIND_HOST"] = settings.ports.bind_host
        env["NODE_API_PORT"] = str(settings.ports.node_api_port(member))
        env["NODE_API_PUBLIC_BASE_URL"] = settings.ports.node_api_base_url(member)
        return env

    env["BOT_TOKEN"] = ""
    env["NODE_API_BIND_HOST"] = ""
    env["NODE_API_PORT"] = ""
    env["NODE_API_PUBLIC_BASE_URL"] = ""
    return env


class _ConsolePrinter:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    def line(self, text: str) -> None:
        with self._lock:
            print(text, flush=True)

    def process_line(self, member: ClusterMember, line: str) -> None:
        label = member.value.upper().ljust(6)
        self.line(f"[{label}] {line}")


class DevClusterManager:
    def __init__(
        self,
        *,
        base_env: Mapping[str, str],
        settings: ClusterSettings,
        command: tuple[str, ...] | None = None,
        cwd: Path | None = None,
        printer: _ConsolePrinter | None = None,
        debug: bool = False,
    ) -> None:
        self._base_env = dict(base_env)
        self._settings = settings
        base_command = command or (sys.executable, str(Path(__file__).with_name("main.py")))
        self._command = (*base_command, "-debug") if debug and "-debug" not in base_command else base_command
        self._cwd = cwd or Path(__file__).resolve().parent
        self._printer = printer or _ConsolePrinter()
        self._processes: dict[ClusterMember, RunningProcess] = {}
        self._process_lock = threading.Lock()
        self._stopping_all = False

    @property
    def members(self) -> tuple[ClusterMember, ...]:
        return self._settings.members

    def start(self, member: ClusterMember) -> None:
        with self._process_lock:
            current = self._processes.get(member)
            if current is not None and current.process.poll() is None:
                self._printer.line(f"{member.value} is already running (pid {current.process.pid}).")
                return
            env = build_process_environment(base_env=self._base_env, settings=self._settings, member=member)
            self._stop_recorded_member(member)
            self._launch(member, env)

    def _launch(self, member: ClusterMember, env: dict[str, str]) -> None:
        process = subprocess.Popen(  # noqa: S603
            list(self._command),
            cwd=self._cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        record: ClusterProcessRecord | None = None
        try:
            record = ClusterProcessRecord.capture(member, process.pid)
            output_thread = threading.Thread(
                target=self._stream_output, args=(member, process),
                name=f"dev-cluster-{member.value}-stdout", daemon=True,
            )
            running = RunningProcess(record, env, process, output_thread)
            self._write_process_record(record)
            self._processes[member] = running
            output_thread.start()
            # A descendant may inherit stdout and hold it open after the member exits.
            threading.Thread(
                target=self._watch_exit, args=(running,),
                name=f"dev-cluster-{member.value}-exit", daemon=True,
            ).start()
        except BaseException:
            self._processes.pop(member, None)
            process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
            if record is not None:
                self._clear_process_record(record)
            raise
        self._printer.line(f"Started {member.value} (pid {process.pid}).")

    def stop(self, member: ClusterMember) -> None:
        # Revoke restart permission before signalling the child or joining its output thread.
        with self._process_lock:
            running = self._processes.pop(member, None)
        if running is None or running.process.poll() is not None:
            if self._stop_recorded_member(member):
                return
            self._printer.line(f"{member.value} is not running.")
            return

        self._terminate_process_group(running.record)
        try:
            running.process.wait(timeout=_KILL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as error:
            raise TimeoutError(f"{member.value} (pid {running.record.pid}) is still running.") from error
        running.output_thread.join(timeout=1.0)
        self._clear_process_record(running.record)

    def restart(self, member: ClusterMember) -> None:
        if member.has_discord_bot:
            self._settings.bot_token(member)
        self.stop(member)
        self.start(member)

    def start_all(self, *, restart: bool = False) -> None:
        launch = self.restart if restart else self.start
        launch(ClusterMember.YUKI)
        self._wait_for_authority()
        for member in self.members:
            if member is not ClusterMember.YUKI:
                launch(member)

    def _wait_for_authority(self) -> None:
        client = AuthorityClient(
            self._settings.ports.authority_base_url, self._settings.authority_token, _AUTHORITY_WAIT_SECONDS
        )
        deadline = monotonic() + _AUTHORITY_WAIT_SECONDS
        while (remaining := deadline - monotonic()) > 0:
            try:
                health = AuthorityHealth.model_validate(client.get_json(AUTHORITY_HEALTH_PATH, timeout=remaining))
                if health.ready:
                    return
            except (requests.ConnectionError, requests.Timeout):
                pass
            except (requests.RequestException, TypeError, ValueError) as error:
                self._printer.line(f"Yuki authority check failed ({error}). Continuing startup.")
                return
            sleep(max(0.0, min(_AUTHORITY_POLL_SECONDS, deadline - monotonic())))
        self._printer.line(f"Yuki authority unavailable after {_AUTHORITY_WAIT_SECONDS:g}s. Continuing startup.")

    def stop_all(self) -> None:
        # A later member can request a restart while an earlier one is shutting down.
        with self._process_lock:
            self._stopping_all = True
        try:
            with ExitStack() as cleanup:
                for member in ClusterMember:
                    cleanup.callback(self.stop, member)
        finally:
            with self._process_lock:
                self._stopping_all = False

    def status_lines(self) -> tuple[str, ...]:
        with self._process_lock:
            return tuple(f"{member.value:<6} {self._member_status(member)}" for member in ClusterMember)

    def _member_status(self, member: ClusterMember) -> str:
        running = self._processes.get(member)
        if running is not None and running.process.poll() is None:
            return f"running pid={running.process.pid}"
        record = self._load_process_record(member)
        if record is not None and record.is_running():
            return f"running pid={record.pid} (unmanaged)"
        if running is not None:
            return f"exited code={running.process.returncode}"
        return "stopped"

    def _stream_output(self, member: ClusterMember, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        stdout: IO[str] = process.stdout
        with stdout:
            for raw_line in stdout:
                self._printer.process_line(member, raw_line.rstrip())

    def _watch_exit(self, running: RunningProcess) -> None:
        member = running.record.member
        return_code = running.process.wait()
        with self._process_lock:
            if self._processes.get(member) is not running:
                return
            owned_record = self._clear_process_record(running.record)
            if self._stopping_all or return_code != DEV_CLUSTER_RESTART_EXIT_CODE or not owned_record:
                self._printer.process_line(member, f"exited with code {return_code}")
                return
            self._printer.line(f"Restart requested by {member.value} (pid {running.record.pid}).")
            try:
                self._launch(member, running.env)
            except (OSError, psutil.Error, RuntimeError) as error:
                self._printer.line(f"Failed to restart {member.value}: {error}")

    def _record_path(self, member: ClusterMember) -> Path:
        return _STATE_DIRECTORY / f"{member.value}.json"

    def _load_process_record(self, member: ClusterMember) -> ClusterProcessRecord | None:
        path = self._record_path(member)
        try:
            record = ClusterProcessRecord.from_json(decode_json(path.read_text(encoding="utf-8")))
            if record.member is not member:
                raise ValueError("Process record belongs to a different member.")
        except FileNotFoundError:
            return None
        except ValueError as error:
            self._printer.line(f"Ignoring invalid {member.value} process record: {error}")
            return None
        return record

    def _write_process_record(self, record: ClusterProcessRecord) -> None:
        path = self._record_path(record.member)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_object(path, record.to_json())

    def _clear_process_record(self, record: ClusterProcessRecord) -> bool:
        path = self._record_path(record.member)
        if self._load_process_record(record.member) != record:
            return False
        path.unlink(missing_ok=True)
        return True

    def _terminate_process_group(self, record: ClusterProcessRecord) -> bool:
        send_signal: Callable[[int, signal.Signals], None] | None = getattr(os, "killpg", None)
        force_signal = signal.Signals.__members__.get("SIGKILL")
        if send_signal is None or force_signal is None:
            raise NotImplementedError("Stopping the dev cluster requires POSIX process groups.")
        if not record.is_running():
            return False
        self._printer.line(f"Stopping {record.member.value} (pid {record.pid}).")
        try:
            send_signal(record.pid, signal.SIGTERM)
        except ProcessLookupError:
            return False
        if self._wait_for_exit(record, _STOP_TIMEOUT_SECONDS):
            return True
        self._printer.line(f"{record.member.value} did not exit in time. Forcing it to stop.")
        try:
            send_signal(record.pid, force_signal)
        except ProcessLookupError:
            return True
        if not self._wait_for_exit(record, _KILL_TIMEOUT_SECONDS):
            raise TimeoutError(f"{record.member.value} (pid {record.pid}) is still running after SIGKILL.")
        return True

    @staticmethod
    def _wait_for_exit(record: ClusterProcessRecord, timeout: float) -> bool:
        deadline = monotonic() + timeout
        while record.is_running():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            sleep(min(_STOP_POLL_SECONDS, remaining))
        return True

    def _stop_recorded_member(self, member: ClusterMember) -> bool:
        record = self._load_process_record(member)
        if record is None:
            return False
        stopped = self._terminate_process_group(record)
        self._clear_process_record(record)
        return stopped


def _print_banner(printer: _ConsolePrinter, settings: ClusterSettings, *, debug: bool) -> None:
    printer.line("=" * _TERMINAL_WIDTH)
    printer.line("Yukibot Dev Cluster")
    printer.line(f"env file: {settings.env_file or 'disabled (environment only)'}")
    printer.line(f"portal: {settings.ports.portal_base_url}")
    printer.line(f"authority: {settings.ports.authority_base_url}")
    for member in settings.members:
        if member.has_discord_bot:
            printer.line(f"node api: {member.value}={settings.ports.node_api_base_url(member)}")
    printer.line(f"debug logging: {'enabled' if debug else 'disabled'}")
    printer.line("commands: status | start <name|all> | stop <name|all> | restart <name|all> | quit")
    printer.line("=" * _TERMINAL_WIDTH)


def _install_signal_handlers() -> None:
    def _handle_signal(signum: int, _frame: object | None) -> None:
        # Unwind first. Stopping children here could re-enter a held lock.
        raise SystemExit(128 + signum)

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        if (signum := signal.Signals.__members__.get(name)) is not None:
            signal.signal(signum, _handle_signal)


def _run_repl(manager: DevClusterManager, printer: _ConsolePrinter) -> int:
    while True:
        try:
            command_text = input("dev-cluster> ").strip()
        except EOFError:
            printer.line("EOF received; stopping all processes.")
            return 0
        except KeyboardInterrupt:
            printer.line("")
            printer.line("Interrupt received; stopping all processes.")
            return 130

        if not command_text:
            continue

        try:
            parts = shlex.split(command_text)
            action = parts[0].casefold()
            if action in {"quit", "exit", "status"} and len(parts) != 1:
                raise ValueError(f"{action} takes no arguments.")
            if action in {"quit", "exit"}:
                return 0
            if action == "status":
                for line in manager.status_lines():
                    printer.line(line)
                continue
            if action in {"start", "stop", "restart"}:
                if len(parts) != 2:
                    raise ValueError(f"{action} requires a target.")
                target = parts[1].casefold()
                if target == "all":
                    if action == "stop":
                        manager.stop_all()
                    else:
                        manager.start_all(restart=action == "restart")
                    continue
                member = ClusterMember(target)
                if action == "start":
                    manager.start(member)
                elif action == "stop":
                    manager.stop(member)
                else:
                    manager.restart(member)
                continue
            raise ValueError(f"Unknown command {action!r}.")
        except (ValueError, OSError, psutil.Error) as xcp:
            printer.line(f"Error: {xcp}")


@dataclass(kw_only=True)
class ClusterArguments(argparse.Namespace):
    env_file: Path | None = field(default_factory=environment_file_path)
    no_start: bool = False
    debug: bool = False


def parse_args(argv: list[str]) -> ClusterArguments:
    parser = argparse.ArgumentParser(description="Run Discord bots and Portal as separate local dev processes.")
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Override YUKIBOT_ENV_FILE (defaults to .env; an empty environment value disables dotenv).",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="Open the control shell without starting processes immediately.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Start every cluster member with project debug logging enabled.",
    )
    return parser.parse_args(argv, namespace=ClusterArguments())


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    printer = _ConsolePrinter()
    with ExitStack() as cleanup:
        try:
            cleanup.enter_context(exclusive_file_lock(_STATE_DIRECTORY / "launcher.lock", blocking=False))
        except BlockingIOError:
            printer.line("Dev cluster is already running. Use its existing terminal.")
            return 1

        env_file = None if args.env_file is None else args.env_file.expanduser().resolve()
        base_env = merged_environment(env_file=env_file)
        settings = settings_from_environment(env=base_env, env_file=env_file)
        _print_banner(printer, settings, debug=args.debug)
        manager = DevClusterManager(base_env=base_env, settings=settings, printer=printer, debug=args.debug)
        _install_signal_handlers()
        cleanup.callback(manager.stop_all)
        if not args.no_start:
            manager.start_all()
        return _run_repl(manager, printer)


if __name__ == "__main__":
    raise SystemExit(main())

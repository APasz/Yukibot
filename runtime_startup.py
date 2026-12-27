from __future__ import annotations

import json
import logging
import logging.config
import os
import sys
import tempfile
import warnings
from threading import Lock


_startup_lock = Lock()
_started = False


def require_supported_runtime(os_name: str = os.name) -> None:
    """Reject unsupported launches before loading settings or installing logging."""
    if os_name == "nt":
        print("Windows not supported!")
        raise SystemExit(2)


def initialise_process() -> None:
    """Prepare process-wide runtime state once before importing application modules."""
    global _started
    with _startup_lock:
        if not _started:
            _initialise_process()
            _started = True


def _initialise_process() -> None:
    import config

    config.initialise_runtime_config()
    from config import (
        ACTIVE_BOT_PROFILE,
        DATA_AUTHORITY_MODE,
        DIR_LOG,
        DIR_LOG_MACHINE,
        DIR_LOG_USER,
        DIR_TMP,
        DIR_UPLOAD,
        DIR_ZIPS,
        FILE_USERS,
        LOGGER_AUDIT,
        LOGGER_TENOR,
        LOGGER_TRAFFIC,
        LOGGER_TTS,
        NODE_NAME,
        SILENT_DEBUG,
        STR_ENCODE,
        DataAuthorityMode,
        ExternalModuleLogFilter,
        HumanLogFormatter,
        MachineJsonFormatter,
        ProjectLogFilter,
        SessionRotatingFileHandler,
        SuppressExpectedGatewayTracebackFilter,
        SuppressKnownWarningsFilter,
        SuppressRepeatedExternalLogsFilter,
        dc_lvl,
        log_file_name,
        root_lvl,
    )

    warnings.filterwarnings(
        action="ignore",
        message=r"'asyncio\.iscoroutinefunction' is deprecated and slated for removal in Python 3\.16; use inspect\.iscoroutinefunction\(\) instead",
        category=DeprecationWarning,
    )
    warnings.filterwarnings(
        action="ignore",
        message=r"websockets\.legacy is deprecated; see .*",
        category=DeprecationWarning,
    )
    warnings.filterwarnings(
        action="ignore",
        message=r"websockets\.server\.WebSocketServerProtocol is deprecated",
        category=DeprecationWarning,
    )
    warnings.filterwarnings(
        action="ignore",
        message=r"remove second argument of ws_handler",
        category=DeprecationWarning,
    )

    DIR_LOG.mkdir(parents=True, exist_ok=True)
    DIR_LOG_USER.mkdir(parents=True, exist_ok=True)
    DIR_LOG_MACHINE.mkdir(parents=True, exist_ok=True)
    DIR_TMP.mkdir(parents=True, exist_ok=True)
    # Multipart parsers use Python's default temporary directory for large uploads.
    tempfile.tempdir = str(DIR_TMP.resolve())
    DIR_UPLOAD.mkdir(parents=True, exist_ok=True)
    DIR_ZIPS.mkdir(parents=True, exist_ok=True)

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "standard": {
                    "()": HumanLogFormatter,
                    "format": "%(asctime)s | %(levelname).1s %(name)-25s - %(message)s",
                },
                "machine_json": {
                    "()": MachineJsonFormatter,
                    "node_name": NODE_NAME,
                    "bot_profile": ACTIVE_BOT_PROFILE.name.value,
                },
            },
            "filters": {
                "suppress_known_warnings": {
                    "()": SuppressKnownWarningsFilter,
                },
                "suppress_expected_gateway_tracebacks": {
                    "()": SuppressExpectedGatewayTracebackFilter,
                },
                "project_logs": {
                    "()": ProjectLogFilter,
                },
                "external_module_logs": {
                    "()": ExternalModuleLogFilter,
                },
                "suppress_repeated_external_logs": {
                    "()": SuppressRepeatedExternalLogsFilter,
                },
            },
            "handlers": {
                "file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("System.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("System.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("System.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "project_logs",
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "system_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("System.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("System.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "project_logs",
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "modules_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("Modules.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("Modules.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("Modules.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "external_module_logs",
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "modules_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("Modules.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("Modules.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "external_module_logs",
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "traffic_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("Traffic.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("Traffic.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("Traffic.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "traffic_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("Traffic.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("Traffic.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "tts_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("TTS.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("TTS.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("TTS.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "tts_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("TTS.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("TTS.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "audit_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("Audit.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("Audit.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("Audit.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "audit_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("Audit.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("Audit.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "tenor_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_USER / log_file_name("Tenor.log")),
                    "legacy_path": str(DIR_LOG / log_file_name("Tenor.log")),
                    "current_link_path": str(DIR_LOG / log_file_name("Tenor.log")),
                    "formatter": "standard",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "tenor_json_file": {
                    "class": SessionRotatingFileHandler,
                    "filename": str(DIR_LOG_MACHINE / log_file_name("Tenor.jsonl")),
                    "legacy_path": str(DIR_LOG / log_file_name("Tenor.jsonl")),
                    "formatter": "machine_json",
                    "encoding": STR_ENCODE,
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "standard",
                    "filters": [
                        "suppress_known_warnings",
                        "suppress_expected_gateway_tracebacks",
                        "suppress_repeated_external_logs",
                    ],
                },
            },
            "root": {
                "level": root_lvl,
                "handlers": [
                    "file",
                    "system_json_file",
                    "modules_file",
                    "modules_json_file",
                    "console",
                ],
            },
            "loggers": {
                # Request URLs and wire traces can contain credentials and signed download links.
                "httpx2": {"level": "WARNING"},
                "httpcore2": {"level": "WARNING"},
                "system": {
                    "level": root_lvl,
                    "handlers": ["file", "system_json_file"],
                    "propagate": False,
                },
                "hikari": {
                    "level": dc_lvl,
                    "handlers": ["modules_file", "modules_json_file"],
                    "propagate": False,
                },
                "lightbulb": {
                    "level": dc_lvl,
                    "handlers": ["modules_file", "modules_json_file"],
                    "propagate": False,
                },
                "linkd": {
                    "level": dc_lvl,
                    "handlers": ["modules_file", "modules_json_file"],
                    "propagate": False,
                },
                LOGGER_TRAFFIC: {
                    "level": root_lvl,
                    "handlers": ["traffic_file", "traffic_json_file"],
                    "propagate": False,
                },
                "aiohttp.access": {
                    "level": root_lvl,
                    "handlers": ["traffic_file", "traffic_json_file"],
                    "propagate": False,
                },
                LOGGER_TTS: {
                    "level": root_lvl,
                    "handlers": ["tts_file", "tts_json_file"],
                    "propagate": False,
                },
                LOGGER_AUDIT: {
                    "level": root_lvl,
                    "handlers": ["audit_file", "audit_json_file"],
                    "propagate": False,
                },
                LOGGER_TENOR: {
                    "level": root_lvl,
                    "handlers": ["tenor_file", "tenor_json_file"],
                    "propagate": False,
                },
            },
        }
    )
    log = logging.getLogger("system")
    log.info(
        f"Log Level={logging._levelToName[root_lvl]} DCLog={logging._levelToName[dc_lvl]} {SILENT_DEBUG=} | sys.argv={str(sys.argv).strip('[]')}"
    )
    if DATA_AUTHORITY_MODE is DataAuthorityMode.LOCAL and not FILE_USERS.exists():
        FILE_USERS.write_text(
            json.dumps({"sudo": [], "user": [], "visitor": []}, indent=4), STR_ENCODE
        )

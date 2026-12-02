from __future__ import annotations

from cmd_voice_common import (
    HFRepoRef,
    PiperPythonVoiceRuntime,
    SpeechContent,
    VoiceJob,
    VoiceRuntimeResetResult,
    group_voice,
    log,
)
from cmd_voice_runtime import VoiceTTSRuntimeMixin


class VoiceTTSService(VoiceTTSRuntimeMixin):
    """Compose voice settings, speech synthesis, and Discord playback."""


__all__ = [
    "HFRepoRef",
    "PiperPythonVoiceRuntime",
    "SpeechContent",
    "VoiceJob",
    "VoiceRuntimeResetResult",
    "VoiceTTSService",
    "group_voice",
    "log",
]
# AiviA APasz

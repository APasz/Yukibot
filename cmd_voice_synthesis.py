"""Local speech synthesis, independent of Discord connections and playback."""

from __future__ import annotations

import asyncio
import contextlib
import io
import wave
from collections.abc import Sequence

import config
from _async_utils import run_blocking, wait_with_deferred_cancellation
from cmd_voice_common import log
from cmd_voice_model import VoiceTTSModelMixin


class VoiceTTSSynthesis(VoiceTTSModelMixin):
    """Render speech to WAV using the configured model runtime."""

    async def _synth_text(self, text: str, voice: str, variant: str | None) -> bytes:
        if not self._engine:
            return b""

        if self._engine_kind == "piper":
            return await self._synth_text_piper(text, voice, variant)

        voice_spec = self._voice_spec(voice, variant)
        return await self._run_synthesis_process(
            (self._engine, "--stdout", "-v", voice_spec, "-s", "165"),
            text,
            description=f"voice={voice_spec}",
        )

    async def _synth_text_piper(self, text: str, voice: str, variant: str | None) -> bytes:
        if not self._engine:
            return b""

        model_path = self._piper_model_path(voice)
        if self._piper_python_loader and model_path:
            synthesis = asyncio.create_task(run_blocking(self._synth_text_piper_python, text, voice, variant))
            try:
                return await asyncio.shield(synthesis)
            except asyncio.CancelledError:
                # Piper cannot interrupt an active native inference. Keep ownership
                # until it finishes so a restarted worker cannot reuse it concurrently.
                with contextlib.suppress(Exception):
                    await wait_with_deferred_cancellation(synthesis)
                raise
        if self._engine == "python":
            log.warning(f"TTS synth failed voice={self._voice_spec(voice, variant)} reason=no_piper_model")
            return b""

        speaker_id = self._piper_speaker_id(voice, variant)
        model_arg = str(model_path) if model_path else voice
        command = [self._engine, "--model", model_arg, "--output_file", "-"]
        if self._piper_config_path:
            command.extend(["--config", self._piper_config_path])
        elif not model_path:
            for data_dir in self._piper_model_search_dirs():
                command.extend(["--data-dir", str(data_dir)])
        if speaker_id is not None:
            command.extend(["--speaker", str(speaker_id)])

        return await self._run_synthesis_process(
            command,
            text,
            description=f"voice={self._voice_spec(voice, variant)} speaker={speaker_id} engine=piper",
        )

    @staticmethod
    async def _run_synthesis_process(command: Sequence[str], text: str, *, description: str) -> bytes:
        """Feed speech through stdin and reap the engine if synthesis is cancelled."""
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        payload = (text.strip() + "\n").encode(config.STR_ENCODE, "replace")
        communication = asyncio.create_task(process.communicate(payload))
        try:
            out, err = await asyncio.shield(communication)
        except BaseException:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            # Keep draining stdout/stderr: waiting for a child with full pipes can deadlock.
            with contextlib.suppress(Exception):
                await wait_with_deferred_cancellation(communication)
            if process.returncode is None:
                await wait_with_deferred_cancellation(asyncio.create_task(process.wait()))
            raise
        if process.returncode != 0:
            error = err.decode(config.STR_ENCODE, "replace").strip() if err else "unknown error"
            log.warning(f"TTS synth failed {description}: code={process.returncode}; {error}")
            return b""
        return out

    def _synth_text_piper_python(self, text: str, voice: str, variant: str | None) -> bytes:
        speaker_id = self._piper_speaker_id(voice, variant)
        voice_runtime = self._piper_python_voice(voice)
        if voice_runtime is None:
            return b""

        buffer = io.BytesIO()
        try:
            with wave.open(buffer, "wb") as wav_file:
                voice_runtime.synthesize_to_wav(text, wav_file, speaker_id=speaker_id)
        except Exception as xcp:
            log.warning(
                f"TTS Piper python synth failed voice={self._voice_spec(voice, variant)} "
                f"speaker={speaker_id}: {type(xcp).__name__}: {xcp}"
            )
            return b""
        return buffer.getvalue()

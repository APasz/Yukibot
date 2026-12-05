from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import deque
from collections.abc import Iterable, Mapping, Sized
from typing import ClassVar, cast

import emoji
import hikari
import hikariwave
from hikari import messages as hikari_messages

import config
from _async_utils import wait_with_deferred_cancellation
from cmd_voice_common import (
    CHANNEL_MENTION_RE,
    STICKER_NAME_SEPARATOR_RE,
    URL_RE,
    USER_MENTION_RE,
    ActivePlayback,
    PlaybackWaitResult,
    SpeechContent,
    SpeechToken,
    TextSubstitutionRule,
    VoiceJob,
    log,
    normalise_voice_text_key,
)
from cmd_voice_core import VoiceTTSCoreMixin
from voice_common import (
    VoiceUdpDiscoveryNetworkError,
    VoiceUdpDiscoveryTimeoutError,
    wav_audio_duration_seconds,
)
from voice_links import parse_voice_link_url
from voice_speech import SpeechNormalisationContext, SpeechNormaliser

tts_log = logging.getLogger(config.LOGGER_TTS)


class VoiceTTSRuntimeMixin(VoiceTTSCoreMixin):
    """Discord message intake, queueing, connections, and playback."""

    _REPLY_PREFIX: ClassVar[str] = "is reply..."
    _FORWARD_PREFIX: ClassVar[str] = "is forwarded..."

    def _queue_preflight_reason(
        self,
        guild_id: hikari.Snowflakeish,
        *,
        require_enabled: bool = False,
        require_worker: bool = False,
    ) -> str | None:
        if require_enabled and not self._enabled:
            return "service_disabled"
        if not self._engine:
            return "no_local_tts_engine"
        if not self._piper_python_runtime_ready():
            return "voice_unavailable"
        if not self.voice_target(guild_id):
            return "guild_unconfigured"
        if require_worker and (not self._worker_task or self._worker_task.done()):
            return "worker_not_running"
        listener_count = self._target_voice_listener_count(guild_id)
        if listener_count == 0:
            return "voice_channel_empty"
        if self._active_voice_connect_backoff(guild_id, listener_count):
            return "voice_connect_backoff"
        return None

    @staticmethod
    def _queue_preflight_error(reason: str) -> str:
        if reason == "no_local_tts_engine":
            return "TTS engine is unavailable on the bot host."
        if reason == "voice_unavailable":
            return "The configured Piper voice model is unavailable on the bot host."
        if reason == "guild_unconfigured":
            return "Voice TTS is not configured for this server."
        if reason == "worker_not_running":
            return "Voice TTS worker is not running."
        if reason == "voice_channel_empty":
            return "No one is in the configured voice channel."
        if reason == "voice_connect_backoff":
            return "Voice connect is temporarily cooling down after a recent failure."
        if reason == "service_disabled":
            return "Voice TTS is disabled."
        return "TTS is unavailable."

    def _try_enqueue_job(self, job: VoiceJob) -> int | None:
        if self._backlog_job_count >= self._MAX_BACKLOG_JOBS:
            return None
        self._queue.put_nowait(job)
        self._backlog_job_count += 1
        return self._backlog_job_count

    async def on_message(self, event: hikari.GuildMessageCreateEvent) -> None:
        if not event.guild_id:
            return

        target = self.voice_target(event.guild_id)
        if not target or not target.has_listening_tts_channel(event.channel_id):
            return

        content = (event.content or "").strip()
        if content.startswith(config.CHAT_IGNORE):
            preview = self._preview(content)
            tts_log.info(
                f"TTS message {event.message_id=} {event.guild_id=} {event.channel_id=} {event.author_id=} "
                f"attachments={len(event.message.attachments)} preview={preview!r} said=no reason=chat_ignore_prefix"
            )
            return

        raw = self._message_speech_input(
            content,
            attachment_count=len(event.message.attachments),
            sticker_count=len(event.message.stickers),
            sticker_names=self._sticker_speech_fragments(event.message.stickers),
            is_reply=self._is_reply_message(event.message),
            is_forward=self._is_forward_message(event.message),
            forwarded_content=self._forwarded_snapshot_speech_input(event.message, event.author_id, event.guild_id),
        )
        preview = self._preview(raw)
        base_log = (
            f"TTS message {event.message_id=} {event.guild_id=} {event.channel_id=} {event.author_id=} "
            f"attachments={len(event.message.attachments)} preview={preview!r}"
        )

        if not event.is_human:
            tts_log.info(f"{base_log} said=no reason=not_human")
            return
        if not self.is_user_listening(event.author_id):
            tts_log.info(f"{base_log} said=no reason=wrong_user")
            return
        if reason := self._queue_preflight_reason(event.guild_id, require_enabled=True):
            tts_log.info(f"{base_log} said=no reason={reason}")
            return

        selected_voice, selected_variant = self.user_voice_variant(event.author_id)
        spoken = await self._normalise_for_speech_async(raw, event, voice=selected_voice)
        if not spoken:
            tts_log.info(f"{base_log} said=no reason=empty_after_normalise")
            return

        voice_spec = self._voice_spec(selected_voice, selected_variant)
        queue_size = self._try_enqueue_job(
            VoiceJob(
                hikari.Snowflake(event.guild_id),
                event.message_id,
                spoken,
                selected_voice,
                selected_variant,
            )
        )
        if queue_size is None:
            log.warning(f"{base_log} said=no reason=queue_full backlog={self._backlog_job_count}")
            return
        tts_log.info(
            f"{base_log} said=queued reason=accepted queue_size={queue_size} "
            f"voice={voice_spec} spoken={self._preview(spoken.render())!r}"
        )

    @classmethod
    def _is_reply_message(cls, message: hikari.Message) -> bool:
        return message.type is hikari.MessageType.REPLY

    @staticmethod
    def _is_forward_message(message: hikari.Message) -> bool:
        reference = message.message_reference
        return (
            reference is not None and getattr(reference, "type", None) is hikari_messages.MessageReferenceType.FORWARD
        )

    @classmethod
    def _message_speech_input(
        cls,
        raw_content: str,
        *,
        attachment_count: int,
        sticker_count: int = 0,
        sticker_names: Iterable[str] = (),
        is_reply: bool = False,
        is_forward: bool = False,
        forwarded_content: str = "",
    ) -> str:
        content = cls._compose_message_speech_body(
            raw_content,
            attachment_count=attachment_count,
            sticker_count=sticker_count,
            sticker_names=sticker_names,
        )
        forwarded = forwarded_content.strip()
        if forwarded:
            content = f"{content}... {forwarded}" if content else forwarded

        prefixes: list[str] = []
        if is_forward:
            prefixes.append(cls._FORWARD_PREFIX)
        if is_reply:
            prefixes.append(cls._REPLY_PREFIX)

        if prefixes:
            prefix_text = " ".join(prefixes)
            if content:
                return f"{prefix_text} {content}"
            return prefix_text
        return content

    @classmethod
    def _compose_message_speech_body(
        cls,
        raw_content: str,
        *,
        attachment_count: int,
        sticker_count: int = 0,
        sticker_names: Iterable[str] = (),
        include_extras_with_content: bool = False,
    ) -> str:
        content = raw_content.strip()
        extras = cls._message_extra_speech(
            attachment_count=attachment_count,
            sticker_count=sticker_count,
            sticker_names=sticker_names,
        )
        if content:
            if extras and include_extras_with_content:
                return f"{content}, {extras}"
            return content
        return extras

    @staticmethod
    def _message_extra_speech(
        *,
        attachment_count: int,
        sticker_count: int,
        sticker_names: Iterable[str] = (),
    ) -> str:
        extras: list[str] = []
        if attachment_count > 0:
            extras.append("attachment" if attachment_count == 1 else f"{attachment_count} attachments")
        resolved_sticker_names = tuple(name for name in sticker_names if name)
        extras.extend(resolved_sticker_names)
        remaining_sticker_count = max(0, sticker_count - len(resolved_sticker_names))
        if remaining_sticker_count > 0:
            extras.append("sticker" if remaining_sticker_count == 1 else f"{remaining_sticker_count} stickers")
        return ", ".join(extras)

    @staticmethod
    def _collection_size(value: object) -> int:
        if value is None or value is hikari.UNDEFINED:
            return 0
        try:
            return len(cast(Sized, value))
        except TypeError:
            return 0

    @classmethod
    def _sticker_speech_fragments(cls, stickers: object) -> tuple[str, ...]:
        if stickers is None or stickers is hikari.UNDEFINED:
            return ()
        try:
            sticker_items = tuple(cast(Iterable[object], stickers))
        except TypeError:
            return ()

        fragments: list[str] = []
        for sticker in sticker_items:
            raw_name = getattr(sticker, "name", None)
            if not isinstance(raw_name, str):
                continue
            fragment = cls._sticker_name_to_speech_fragment(raw_name)
            if fragment:
                fragments.append(fragment)
        return tuple(fragments)

    @staticmethod
    def _sticker_name_to_speech_fragment(raw_name: str) -> str | None:
        cleaned_name = re.sub(r"\s+", " ", raw_name).strip()
        if not cleaned_name:
            return None

        # Remove whole emoji sequences so their joiners cannot survive as orphaned name characters.
        spoken_name = emoji.replace_emoji(cleaned_name, replace="_")
        tag_name = STICKER_NAME_SEPARATOR_RE.sub("_", normalise_voice_text_key(spoken_name))
        tag_name = re.sub(r"_+", "_", tag_name).strip("_")
        if tag_name:
            return f":{tag_name}:"
        return cleaned_name

    def _forwarded_snapshot_speech_input(
        self,
        message: hikari.Message,
        source_user_id: hikari.Snowflakeish,
        guild_id: hikari.Snowflake | None,
    ) -> str:
        snapshots = getattr(message, "message_snapshots", hikari.UNDEFINED)
        if snapshots is None or snapshots is hikari.UNDEFINED:
            return ""
        try:
            snapshot_items = tuple(cast(Iterable[object], snapshots))
        except TypeError:
            return ""

        rendered_snapshots: list[str] = []
        for snapshot in snapshot_items:
            content = self._replace_mentions_with_context(
                getattr(snapshot, "content", "") or "",
                source_user_id=int(source_user_id),
                guild_id=guild_id,
                user_mentions=cast(
                    Mapping[hikari.Snowflake, object] | hikari.UndefinedType,
                    getattr(snapshot, "user_mentions", hikari.UNDEFINED),
                ),
            )
            rendered = self._compose_message_speech_body(
                content,
                attachment_count=self._collection_size(getattr(snapshot, "attachments", None)),
                sticker_count=self._collection_size(getattr(snapshot, "stickers", None)),
                sticker_names=self._sticker_speech_fragments(getattr(snapshot, "stickers", None)),
                include_extras_with_content=True,
            )
            if rendered:
                rendered_snapshots.append(rendered)
        return "... ".join(rendered_snapshots)

    async def queue_say(
        self,
        guild_id: hikari.Snowflakeish,
        message_id: hikari.Snowflakeish,
        text: str,
        user_id: hikari.Snowflakeish | None = None,
    ) -> tuple[str, int]:
        if reason := self._queue_preflight_reason(guild_id, require_worker=True):
            raise RuntimeError(self._queue_preflight_error(reason))

        selected_voice, selected_variant = (
            self.user_voice_variant_for_say(user_id) if user_id is not None else (self.voice, self.variant)
        )
        spoken = await self._normalise_for_speech_async(text, user_id=user_id, voice=selected_voice)
        if not spoken:
            raise ValueError("No speakable text after normalisation.")

        guild = hikari.Snowflake(guild_id)
        message = hikari.Snowflake(message_id)
        voice_spec = self._voice_spec(selected_voice, selected_variant)
        queue_size = self._try_enqueue_job(VoiceJob(guild, message, spoken, selected_voice, selected_variant))
        if queue_size is None:
            raise RuntimeError("Voice TTS backlog is full. Try again once the queue drains.")
        tts_log.info(
            f"TTS command queued guild={guild} message_id={message} "
            f"queue_size={queue_size} voice={voice_spec} spoken={self._preview(spoken.render())!r}"
        )
        return spoken.render(), queue_size

    async def queue_relay_message(
        self,
        guild_id: hikari.Snowflakeish,
        channel_id: hikari.Snowflakeish,
        message_id: hikari.Snowflakeish,
        text: str,
        *,
        user_id: hikari.Snowflakeish | None,
    ) -> tuple[str, int]:
        guild = hikari.Snowflake(guild_id)
        channel = hikari.Snowflake(channel_id)
        if user_id is None:
            raise RuntimeError("Relay author is not linked to a Discord user.")
        target = self.voice_target(guild)
        if target is None:
            raise RuntimeError("Voice TTS is not configured for this server.")
        if not target.has_listening_tts_channel(channel):
            raise RuntimeError("Relay message was not posted in an active TTS channel.")
        if not target.relay_tts_enabled:
            raise RuntimeError("Relay TTS is disabled for this server.")
        if not self.is_user_listening(user_id):
            raise RuntimeError("Relay author is not listening to TTS.")
        if reason := self._queue_preflight_reason(guild, require_enabled=True, require_worker=True):
            raise RuntimeError(self._queue_preflight_error(reason))

        selected_voice, selected_variant = self.user_voice_variant(user_id)
        spoken = await self._normalise_for_speech_async(text, user_id=user_id, voice=selected_voice)
        if not spoken:
            raise ValueError("No speakable relay text after normalisation.")

        message = hikari.Snowflake(message_id)
        voice_spec = self._voice_spec(selected_voice, selected_variant)
        queue_size = self._try_enqueue_job(VoiceJob(guild, message, spoken, selected_voice, selected_variant))
        if queue_size is None:
            raise RuntimeError("Voice TTS backlog is full. Try again once the queue drains.")
        tts_log.info(
            f"TTS relay queued guild={guild} channel={channel} message_id={message} user_id={int(user_id)} "
            f"queue_size={queue_size} voice={voice_spec} spoken={self._preview(spoken.render())!r}"
        )
        return spoken.render(), queue_size

    async def _normalise_for_speech_async(
        self,
        content: str,
        event: hikari.GuildMessageCreateEvent | None = None,
        user_id: hikari.Snowflakeish | None = None,
        *,
        voice: str | None = None,
    ) -> SpeechContent:
        text = content.strip()
        if not text:
            return SpeechContent(())

        context = self._speech_normalisation_context(event=event, user_id=user_id, voice=voice)
        self._refresh_voice_link_rules_if_needed()
        normaliser = self._speech_normaliser()
        text = self._speech_text_with_mentions(text, event)
        text = await self._replace_links_async(text, substitutions=context.substitutions, normaliser=normaliser)
        return normaliser.normalise(text, context, links_resolved=True)

    async def _replace_links_async(
        self,
        text: str,
        *,
        substitutions: Mapping[str, TextSubstitutionRule] | None = None,
        normaliser: SpeechNormaliser | None = None,
    ) -> str:
        normaliser = self._speech_normaliser() if normaliser is None else normaliser
        parts: list[str] = []
        cursor = 0
        for match in URL_RE.finditer(text):
            parts.append(text[cursor : match.start()])
            parts.append(
                await self._replace_link_async(match.group(0), substitutions=substitutions, normaliser=normaliser)
            )
            cursor = match.end()
        parts.append(text[cursor:])
        return "".join(parts)

    async def _replace_link_async(
        self,
        raw_url: str,
        *,
        substitutions: Mapping[str, TextSubstitutionRule] | None = None,
        normaliser: SpeechNormaliser | None = None,
    ) -> str:
        normaliser = self._speech_normaliser() if normaliser is None else normaliser
        trimmed_url = raw_url.rstrip(".,!?;:")
        if not trimmed_url:
            return " "
        if substituted := normaliser.url_substitution_target(trimmed_url, substitutions=substitutions):
            return f" {substituted} "

        parsed = parse_voice_link_url(trimmed_url)
        if parsed is None or not (hostname := parsed.hostname):
            return " link "

        mod_name = await self._mod_link_name(trimmed_url)
        if mod_name:
            return f" mod {mod_name} "

        spoken = normaliser.describe_link(hostname, parsed.path)
        return f" {spoken} "

    async def _worker_loop(self) -> None:
        pending_jobs: deque[VoiceJob] = deque()
        current_playback: ActivePlayback | None = None
        queued_playback: ActivePlayback | None = None
        inflight_jobs: list[VoiceJob] = []

        try:
            while True:
                if current_playback is None:
                    job = pending_jobs.popleft() if pending_jobs else await self._queue.get()
                    batch = [job]
                    inflight_jobs = batch
                    try:
                        await self._collect_batch(batch, pending_jobs)
                        current_playback = await self._enqueue_job_batch(batch)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception(f"Voice TTS failed for message_id={job.message_id} batch_size={len(batch)}")
                    if current_playback is None:
                        self._mark_jobs_done(batch)
                    inflight_jobs = []
                    continue

                if queued_playback is None:
                    await self._buffer_jobs_until_tail(current_playback, pending_jobs)
                    if current_playback.done_event.is_set():
                        await self._finalize_playback(current_playback)
                        current_playback = None
                        continue

                    if not pending_jobs:
                        await self._buffer_jobs_until_ready_or_done(current_playback, pending_jobs)
                        if current_playback.done_event.is_set():
                            await self._finalize_playback(current_playback)
                            current_playback = None
                            continue
                        if not pending_jobs:
                            continue

                    job = pending_jobs.popleft()
                    batch = [job]
                    inflight_jobs = batch
                    try:
                        await self._collect_batch(batch, pending_jobs)
                        queued_playback = await self._enqueue_job_batch(batch, predecessor=current_playback)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception(f"Voice TTS failed for message_id={job.message_id} batch_size={len(batch)}")
                    if queued_playback is None:
                        self._mark_jobs_done(batch)
                    inflight_jobs = []
                    continue

                await self._buffer_jobs_until_done(current_playback, pending_jobs)
                await self._finalize_playback(current_playback)
                current_playback = queued_playback
                queued_playback = None
        finally:
            if inflight_jobs:
                self._mark_jobs_done(inflight_jobs)
            if pending_jobs:
                self._mark_jobs_done(pending_jobs)
            playbacks = tuple(playback for playback in (current_playback, queued_playback) if playback is not None)
            monitors = tuple(playback.monitor_task for playback in playbacks if playback.monitor_task is not None)
            for monitor in monitors:
                monitor.cancel()
            cleanup_cancelled = False
            if monitors:
                cleanup_cancelled = await wait_with_deferred_cancellation(
                    asyncio.gather(*monitors, return_exceptions=True)
                )
            for playback in playbacks:
                self._mark_jobs_done(playback.jobs)
            if cleanup_cancelled:
                raise asyncio.CancelledError

    async def _collect_batch(self, batch: list[VoiceJob], pending_jobs: deque[VoiceJob]) -> None:
        first_job = batch[0]
        deadline = asyncio.get_running_loop().time() + self._QUEUE_BATCH_WINDOW_SECONDS
        batch_len = first_job.speech.rendered_len()

        while len(batch) < self._MAX_BATCHED_JOBS:
            if pending_jobs:
                next_job = pending_jobs[0]
                fetched_from_queue = False
            else:
                timeout = deadline - asyncio.get_running_loop().time()
                if timeout <= 0:
                    break
                try:
                    async with asyncio.timeout(timeout):
                        next_job = await self._queue.get()
                except TimeoutError:
                    break
                fetched_from_queue = True

            if not self._jobs_can_batch(first_job, next_job):
                if fetched_from_queue:
                    pending_jobs.appendleft(next_job)
                break

            next_len = batch_len + self._batched_message_additional_len(batch[-1].speech, next_job.speech)
            if next_len > self._MAX_SPOKEN_CHARS:
                if fetched_from_queue:
                    pending_jobs.appendleft(next_job)
                break

            if not fetched_from_queue:
                pending_jobs.popleft()
            batch.append(next_job)
            batch_len = next_len

    @staticmethod
    def _jobs_can_batch(left: VoiceJob, right: VoiceJob) -> bool:
        return left.guild_id == right.guild_id and left.voice == right.voice and left.variant == right.variant

    async def _enqueue_job_batch(
        self,
        jobs: list[VoiceJob],
        predecessor: ActivePlayback | None = None,
    ) -> ActivePlayback | None:
        job = jobs[0]
        connection = await self._ensure_connection(job.guild_id)
        if not connection:
            log.warning(f"TTS job dropped {job.message_id=} batch_size={len(jobs)} said=no reason=no_voice_connection")
            return

        self._recover_stale_player_task(connection, job.message_id)

        text = self._render_batched_speech(job.speech for job in jobs)
        audio = await self._synth_text(text, job.voice, job.variant)
        if not audio:
            log.warning(f"TTS job dropped {job.message_id=} batch_size={len(jobs)} said=no reason=tts_synth_empty")
            return None

        source: hikariwave.AudioSource
        music_channel = self._active_music_channel(job.guild_id)
        if self._music_duck_handler:
            ducked_playback = await self._music_duck_handler(job.guild_id, job.message_id, audio)
            if ducked_playback is not None:
                connection, source = ducked_playback
                playback = ActivePlayback(
                    jobs=tuple(jobs),
                    text=text,
                    connection=connection,
                    source=source,
                    begin_timeout_seconds=self._playback_begin_timeout_seconds(predecessor),
                    timeout_seconds=self._playback_timeout_seconds(text),
                    expected_duration_seconds=wav_audio_duration_seconds(audio),
                )
                playback.monitor_task = asyncio.create_task(
                    self._monitor_playback(playback),
                    name=f"voice-tts-playback-{job.message_id}",
                )
                tts_log.info(
                    f"TTS job ducked-to-player {job.message_id=} batch_size={len(jobs)} "
                    f"voice={self._voice_spec(job.voice, job.variant)} spoken={self._preview(text)!r}"
                )
                return playback
            if music_channel is not None and connection.channel_id == music_channel:
                log.warning(
                    f"TTS job dropped {job.message_id=} batch_size={len(jobs)} said=no reason=music_duck_unavailable"
                )
                return None

        source = hikariwave.BufferAudioSource(audio, name=f"tts-{job.message_id}")
        result = await connection.player.add_queue(source)
        if not result.success:
            log.warning(
                f"TTS job dropped {job.message_id=} batch_size={len(jobs)} "
                f"said=no reason=player_rejected detail={result.reason}"
            )
            return None

        playback = ActivePlayback(
            jobs=tuple(jobs),
            text=text,
            connection=connection,
            source=source,
            begin_timeout_seconds=self._playback_begin_timeout_seconds(predecessor),
            timeout_seconds=self._playback_timeout_seconds(text),
            expected_duration_seconds=wav_audio_duration_seconds(audio),
        )
        playback.monitor_task = asyncio.create_task(
            self._monitor_playback(playback),
            name=f"voice-tts-playback-{job.message_id}",
        )

        tts_log.info(
            f"TTS job queued-to-player {job.message_id=} queue_len={connection.player.queue} "
            f"batch_size={len(jobs)} voice={self._voice_spec(job.voice, job.variant)} "
            f"spoken={self._preview(text)!r}"
        )
        return playback

    async def _buffer_jobs_until_tail(self, playback: ActivePlayback, pending_jobs: deque[VoiceJob]) -> None:
        while not playback.done_event.is_set():
            timeout = self._time_until_late_join(playback)
            if timeout is not None and timeout <= 0:
                return

            result, job = await self._await_job_or_playback(playback, timeout)
            if result is PlaybackWaitResult.JOB and job is not None:
                pending_jobs.append(job)
                continue
            if result is PlaybackWaitResult.DONE:
                return
            if result is PlaybackWaitResult.TIMEOUT:
                return

    async def _buffer_jobs_until_ready_or_done(self, playback: ActivePlayback, pending_jobs: deque[VoiceJob]) -> None:
        while not playback.done_event.is_set() and not pending_jobs:
            result, job = await self._await_job_or_playback(playback)
            if result is PlaybackWaitResult.JOB and job is not None:
                pending_jobs.append(job)
                return
            if result is PlaybackWaitResult.DONE:
                return

    async def _buffer_jobs_until_done(self, playback: ActivePlayback, pending_jobs: deque[VoiceJob]) -> None:
        while not playback.done_event.is_set():
            result, job = await self._await_job_or_playback(playback)
            if result is PlaybackWaitResult.JOB and job is not None:
                pending_jobs.append(job)
                continue
            return

    async def _await_job_or_playback(
        self,
        playback: ActivePlayback,
        timeout: float | None = None,
    ) -> tuple[PlaybackWaitResult, VoiceJob | None]:
        queue_task = asyncio.create_task(self._queue.get())
        done_task = asyncio.create_task(playback.done_event.wait())
        tasks = (cast(asyncio.Task[object], queue_task), cast(asyncio.Task[object], done_task))
        wait_completed = False
        job: VoiceJob | None = None
        try:
            done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            wait_completed = True
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            cleanup_cancelled = await wait_with_deferred_cancellation(asyncio.gather(*tasks, return_exceptions=True))
            if not queue_task.cancelled():
                job = queue_task.result()
            if not wait_completed or cleanup_cancelled:
                if job is not None:
                    self._queue.put_nowait(job)
                    self._queue.task_done()
                if cleanup_cancelled:
                    raise asyncio.CancelledError

        if job is not None:
            return PlaybackWaitResult.JOB, job
        if done_task in done:
            return PlaybackWaitResult.DONE, None
        return PlaybackWaitResult.TIMEOUT, None

    async def _finalize_playback(self, playback: ActivePlayback) -> None:
        if playback.monitor_task:
            await playback.monitor_task
        self._mark_jobs_done(playback.jobs)

    def _mark_jobs_done(self, jobs: Iterable[VoiceJob]) -> None:
        completed = 0
        for _ in jobs:
            self._queue.task_done()
            completed += 1
        self._backlog_job_count = max(0, self._backlog_job_count - completed)

    def _time_until_late_join(self, playback: ActivePlayback) -> float | None:
        if playback.started_at is None or playback.expected_duration_seconds is None:
            return None

        late_join_tail = self._late_join_tail_seconds(playback.expected_duration_seconds)
        deadline = playback.started_at + max(playback.expected_duration_seconds - late_join_tail, 0.0)
        return deadline - asyncio.get_running_loop().time()

    @classmethod
    def _late_join_tail_seconds(cls, duration_seconds: float) -> float:
        return min(
            cls._QUEUE_LATE_JOIN_TAIL_MAX_SECONDS,
            max(cls._QUEUE_LATE_JOIN_TAIL_MIN_SECONDS, duration_seconds * cls._QUEUE_LATE_JOIN_TAIL_RATIO),
        )

    def _playback_begin_timeout_seconds(self, predecessor: ActivePlayback | None) -> float:
        if predecessor is None:
            return 5.0
        return max(5.0, self._remaining_playback_seconds(predecessor) + 5.0)

    def _remaining_playback_seconds(self, playback: ActivePlayback) -> float:
        if playback.started_at is not None and playback.expected_duration_seconds is not None:
            elapsed = asyncio.get_running_loop().time() - playback.started_at
            return max(playback.expected_duration_seconds - elapsed, 0.0)
        if playback.expected_duration_seconds is not None:
            return playback.expected_duration_seconds
        return playback.timeout_seconds

    async def _ensure_connection(self, guild_id: hikari.Snowflake) -> hikariwave.VoiceConnection | None:
        target = self.voice_target(guild_id)
        if not target:
            return None

        target_channel = target.voice_channel
        connection = self._voice_client.get_connection(guild_id=guild_id)
        listeners = self._target_voice_listener_count(guild_id)
        music_channel = self._active_music_channel(guild_id)

        if music_channel is not None and music_channel != target_channel:
            tts_log.info(
                f"TTS voice skip connect {guild_id=} channel={target_channel} "
                f"reason=music_active_other_channel active_channel={music_channel}"
            )
            return None

        if connection and connection.channel_id == target_channel:
            state_name = self._connection_state_name(connection)
            if self._connection_is_ready(connection):
                self._clear_voice_connect_backoff(guild_id)
                if listeners == 0:
                    tts_log.info(
                        f"TTS voice not ready {guild_id=} channel={target_channel} mode=disconnect_empty_channel"
                    )
                    with contextlib.suppress(Exception):
                        await self._voice_client.disconnect(channel_id=target_channel)
                    return None
                tts_log.info(f"TTS voice ready {guild_id=} channel={target_channel} mode=reuse state={state_name}")
                return connection

        if listeners == 0:
            tts_log.info(f"TTS voice skip connect {guild_id=} channel={target_channel} reason=channel_empty")
            return None

        active_backoff = self._active_voice_connect_backoff(guild_id, listeners)
        if active_backoff is not None:
            remaining = active_backoff.retry_at_monotonic - asyncio.get_running_loop().time()
            tts_log.info(
                f"TTS voice skip connect {guild_id=} channel={target_channel} "
                f"reason={active_backoff.reason} cooldown_remaining={remaining:.1f}s "
                f"detail={active_backoff.detail}"
            )
            return None

        if connection and connection.channel_id == target_channel:
            state_name = self._connection_state_name(connection)
            log.warning(
                f"TTS stale voice connection {guild_id=} channel={target_channel} mode=reset state={state_name}"
            )
            await self._reset_voice_connection(guild_id, target_channel)
            connection = None

        if connection:
            try:
                tts_log.info(
                    f"TTS moving voice {guild_id=} from={connection.channel_id} to={target_channel} "
                    f"mode=move timeout={self._VOICE_CONNECT_TIMEOUT_SECONDS:.1f}s"
                )
                moved = await asyncio.wait_for(
                    self._voice_client.move(target_channel, guild_id=guild_id, deaf=True),
                    timeout=self._VOICE_CONNECT_TIMEOUT_SECONDS,
                )
                if self._connection_is_ready(moved):
                    self._clear_voice_connect_backoff(guild_id)
                    tts_log.info(
                        f"TTS voice moved {guild_id=} channel={target_channel} "
                        f"state={self._connection_state_name(moved)}"
                    )
                    return moved
                log.warning(
                    f"TTS voice move returned unready connection {guild_id=} channel={target_channel} "
                    f"state={self._connection_state_name(moved)}; resetting"
                )
            except asyncio.TimeoutError:
                log.warning(
                    f"TTS move attempt timed out {guild_id=} channel={target_channel} "
                    f"timeout={self._VOICE_CONNECT_TIMEOUT_SECONDS:.1f}s; resetting"
                )
            except Exception as xcp:
                log.warning(f"TTS move attempt failed {guild_id=}: {type(xcp).__name__}: {xcp}")
            await self._reset_voice_connection(guild_id, target_channel)
            await asyncio.sleep(0.35)

        me = self.bot.get_me()
        if me and (state := self.bot.cache.get_voice_state(guild_id, me.id)):
            if state.channel_id:
                log.warning(f"TTS stale voice-state detected {guild_id=} cached_channel={state.channel_id}; resetting")
                with contextlib.suppress(Exception):
                    await self.bot.update_voice_state(guild_id, None)
                await asyncio.sleep(0.35)

        last_xcp: Exception | None = None
        for attempt in range(1, 4):
            try:
                tts_log.info(
                    f"TTS connecting voice {guild_id=} channel={target_channel} attempt={attempt} "
                    f"timeout={self._VOICE_CONNECT_TIMEOUT_SECONDS:.1f}s"
                )
                connected = await asyncio.wait_for(
                    self._voice_client.connect(guild_id, target_channel, deaf=True),
                    timeout=self._VOICE_CONNECT_TIMEOUT_SECONDS,
                )
                if not self._connection_is_ready(connected):
                    raise RuntimeError(
                        f"Voice connection entered unexpected state={self._connection_state_name(connected)}"
                    )
                self._clear_voice_connect_backoff(guild_id)
                return connected
            except VoiceUdpDiscoveryTimeoutError as xcp:
                last_xcp = xcp
                log.warning(
                    f"TTS connect attempt failed {guild_id=} attempt={attempt} "
                    f"reason=udp_discovery_timeout detail={xcp}"
                )
            except VoiceUdpDiscoveryNetworkError as xcp:
                last_xcp = xcp
                log.warning(
                    f"TTS connect attempt failed {guild_id=} attempt={attempt} "
                    f"reason=udp_discovery_network_error detail={xcp}"
                )
            except asyncio.TimeoutError as xcp:
                last_xcp = xcp
                log.warning(
                    f"TTS connect attempt timed out {guild_id=} attempt={attempt} "
                    f"timeout={self._VOICE_CONNECT_TIMEOUT_SECONDS:.1f}s"
                )
            except Exception as xcp:
                last_xcp = xcp
                log.warning(f"TTS connect attempt failed {guild_id=} attempt={attempt}: {type(xcp).__name__}: {xcp}")
            await self._reset_voice_connection(guild_id, target_channel)
            await asyncio.sleep(0.45)

        if last_xcp:
            self._record_voice_connect_failure(guild_id, listeners, last_xcp)
            log.error(f"TTS unable to establish voice connection {guild_id=}: {type(last_xcp).__name__}: {last_xcp}")
        return None

    async def _monitor_playback(self, playback: ActivePlayback) -> None:
        job = playback.jobs[0]

        def pred(e):
            return e.guild_id == job.guild_id and e.audio is playback.source

        try:
            begin_timed_out = False
            try:
                await self.bot.wait_for(hikariwave.AudioBeginEvent, playback.begin_timeout_seconds, pred)
                playback.started_at = asyncio.get_running_loop().time()
                tts_log.info(f"TTS audio begin {job.message_id=} timeout={playback.timeout_seconds:.1f}s")
            except asyncio.TimeoutError:
                begin_timed_out = True
                log.warning(f"TTS audio begin timeout {job.message_id=} continuing wait_for_end")

            try:
                end_timeout = playback.timeout_seconds + (playback.begin_timeout_seconds if begin_timed_out else 0.0)
                await self.bot.wait_for(hikariwave.AudioEndEvent, end_timeout, pred)
                tts_log.info(f"TTS job completed {job.message_id=} batch_size={len(playback.jobs)} said=yes")
            except asyncio.TimeoutError:
                state = getattr(playback.connection.player.state, "name", str(playback.connection.player.state))
                log.warning(
                    f"TTS audio end timeout {job.message_id=} state={state} "
                    f"elapsed={playback.connection.player.elapsed:.2f}s "
                    f"queue_len={len(playback.connection.player.queue)} timeout={playback.timeout_seconds:.1f}s"
                )
                with contextlib.suppress(Exception):
                    await playback.connection.player.stop()
                with contextlib.suppress(Exception):
                    await self._voice_client.disconnect(guild_id=job.guild_id)
                await asyncio.sleep(0.35)
                log.warning(
                    f"TTS job dropped {job.message_id=} batch_size={len(playback.jobs)} "
                    "said=no reason=playback_timeout_or_reset"
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(
                f"TTS playback monitor failed for message_id={job.message_id} batch_size={len(playback.jobs)}"
            )
        finally:
            playback.done_event.set()

    def _recover_stale_player_task(self, connection: hikariwave.VoiceConnection, message_id: hikari.Snowflake):
        player = connection.player
        task = getattr(player, "_player_task", None)
        if not task:
            return
        if not task.done():
            return

        cancelled = task.cancelled()
        error: Exception | None = None
        if not cancelled:
            with contextlib.suppress(Exception):
                error = task.exception()

        setattr(player, "_player_task", None)
        if error:
            log.warning(
                f"TTS recovered stale player task {message_id=} cancelled={cancelled} error={type(error).__name__}: {error}"
            )
        else:
            log.warning(f"TTS recovered stale player task {message_id=} cancelled={cancelled}")

    def _speech_normaliser(self) -> SpeechNormaliser:
        return SpeechNormaliser(
            corrections=self._text_corrections,
            link_rules=self._voice_link_rules,
            supports_ipa=self.voice_supports_ipa_pronunciations,
            max_spoken_chars=self._MAX_SPOKEN_CHARS,
            fuzzy_autocorrect_min_len=self._FUZZY_AUTOCORRECT_MIN_LEN,
            preview_chars=self._LOG_PREVIEW_CHARS,
        )

    def _describe_link(self, hostname: str, path: str) -> str:
        return self._speech_normaliser().describe_link(hostname, path)

    def _speech_text_with_mentions(self, text: str, event: hikari.GuildMessageCreateEvent | None) -> str:
        if event is not None:
            return self._replace_mentions_with_names(text, event)
        text = USER_MENTION_RE.sub(" user ", text)
        return CHANNEL_MENTION_RE.sub(" channel ", text)

    def _normalise_for_speech(
        self,
        content: str,
        event: hikari.GuildMessageCreateEvent | None = None,
        user_id: hikari.Snowflakeish | None = None,
        *,
        links_resolved: bool = False,
        voice: str | None = None,
    ) -> SpeechContent:
        if not content.strip():
            return SpeechContent(())
        context = self._speech_normalisation_context(event=event, user_id=user_id, voice=voice)
        if not links_resolved:
            self._refresh_voice_link_rules_if_needed()
        text = self._speech_text_with_mentions(content, event)
        return self._speech_normaliser().normalise(text, context, links_resolved=links_resolved)

    def _speech_normalisation_context(
        self,
        *,
        event: hikari.GuildMessageCreateEvent | None,
        user_id: hikari.Snowflakeish | None,
        voice: str | None = None,
    ) -> SpeechNormalisationContext:
        source_user_id: int | None = None
        if event is not None:
            source_user_id = int(event.author_id)
        elif user_id is not None:
            source_user_id = int(user_id)

        if source_user_id is None:
            selected_voice = self.voice if voice is None else voice
            return SpeechNormalisationContext(
                source_user_id=None,
                selected_voice=selected_voice,
                pronunciations=self.global_pronunciations(selected_voice),
                substitutions={},
                fuzzy_autocorrect_enabled=True,
            )

        selected_voice = voice if voice is not None else self.user_voice_variant(source_user_id)[0]
        settings = self._user_settings.get(source_user_id)
        return SpeechNormalisationContext(
            source_user_id=source_user_id,
            selected_voice=selected_voice,
            pronunciations=self.user_pronunciations(source_user_id, selected_voice),
            substitutions={} if settings is None else settings.substitutions,
            fuzzy_autocorrect_enabled=True if settings is None else settings.autocorrect,
        )

    @staticmethod
    def _batched_message_separator(previous: SpeechContent, current: SpeechContent) -> str:
        return " " if previous.ends_with_emoji() and current.starts_with_emoji() else "\n"

    @classmethod
    def _batched_message_additional_len(cls, previous: SpeechContent, current: SpeechContent) -> int:
        separator = cls._batched_message_separator(previous, current)
        previous_last = previous.last_token()
        current_first = current.first_token()
        if (
            separator == " "
            and previous_last is not None
            and current_first is not None
            and previous_last.can_merge_emoji_repeat(current_first)
        ):
            added_len = previous_last.merge_emoji_repeat(current_first).rendered_len() - previous_last.rendered_len()
            for token in current.tokens[1:]:
                if token.text:
                    added_len += 1 + token.rendered_len()
            return added_len

        return len(separator) + current.rendered_len()

    @classmethod
    def _render_batched_speech(cls, contents: Iterable[SpeechContent]) -> str:
        rendered: list[str] = []
        previous: SpeechContent | None = None
        last_token: SpeechToken | None = None

        for raw_content in contents:
            if not raw_content:
                continue
            current_tokens = [token for token in raw_content.tokens if token.text]
            if not current_tokens:
                continue

            if previous is None:
                rendered.append(current_tokens[0].render())
                last_token = current_tokens[0]
                start_index = 1
            else:
                separator = cls._batched_message_separator(previous, raw_content)
                first_token = current_tokens[0]
                if separator == " " and last_token is not None and last_token.can_merge_emoji_repeat(first_token):
                    last_token = last_token.merge_emoji_repeat(first_token)
                    rendered[-1] = last_token.render()
                    start_index = 1
                else:
                    rendered.extend((separator, first_token.render()))
                    last_token = first_token
                    start_index = 1

            for token in current_tokens[start_index:]:
                rendered.extend((" ", token.render()))
                last_token = token

            previous = raw_content

        return "".join(rendered)

    def _replace_mentions_with_names(self, text: str, event: hikari.GuildMessageCreateEvent) -> str:
        message = event.message
        return self._replace_mentions_with_context(
            text,
            source_user_id=int(event.author_id),
            guild_id=event.guild_id,
            member_mentions=message.get_member_mentions(),
            user_mentions=message.user_mentions,
            channel_mentions=message.channel_mentions,
        )

    def _replace_mentions_with_context(
        self,
        text: str,
        *,
        source_user_id: int,
        guild_id: hikari.Snowflake | None,
        member_mentions: Mapping[hikari.Snowflake, object] | hikari.UndefinedType = hikari.UNDEFINED,
        user_mentions: Mapping[hikari.Snowflake, object] | hikari.UndefinedType = hikari.UNDEFINED,
        channel_mentions: Mapping[hikari.Snowflake, object] | hikari.UndefinedType = hikari.UNDEFINED,
    ) -> str:
        settings = self._user_settings.get(source_user_id)
        user_mention_overrides = {} if settings is None else settings.mention_overrides
        global_mention_overrides = self._text_corrections.mention_overrides

        def resolved_username(member: object | None = None, user: object | None = None) -> str | None:
            if member is not None:
                name = getattr(member, "username", None)
                if isinstance(name, str) and name:
                    return name
                member_user = getattr(member, "user", None)
                nested_name = getattr(member_user, "username", None)
                if isinstance(nested_name, str) and nested_name:
                    return nested_name
            if user is not None:
                name = getattr(user, "username", None)
                if isinstance(name, str) and name:
                    return name
            return None

        def user_name(match: re.Match[str]) -> str:
            user_id = hikari.Snowflake(int(match.group(1)))
            display_name: str | None = None
            username: str | None = None

            if member_mentions is not hikari.UNDEFINED and (member := member_mentions.get(user_id)):
                display_name = getattr(member, "display_name", None)
                username = resolved_username(member=member)
            elif user_mentions is not hikari.UNDEFINED and (user := user_mentions.get(user_id)):
                username = resolved_username(user=user)
                display_name = getattr(user, "display_name", None) or username
            elif guild_id is not None and (member := self.bot.cache.get_member(guild_id, user_id)):
                display_name = member.display_name
                username = resolved_username(member=member)
            elif user := self.bot.cache.get_user(user_id):
                username = resolved_username(user=user)
                display_name = user.display_name or username

            override = user_mention_overrides.get(int(user_id))
            if override is not None:
                return f" {override} "

            if display_name is not None and username is not None and display_name == username:
                global_override = global_mention_overrides.get(int(user_id))
                if global_override is not None:
                    return f" {global_override} "

            return f" {display_name or username or 'user'} "

        def channel_name(match: re.Match[str]) -> str:
            channel_id = hikari.Snowflake(int(match.group(1)))
            name: str | None = None

            if channel_mentions is not hikari.UNDEFINED and (channel := channel_mentions.get(channel_id)):
                name = getattr(channel, "name", None)
            elif channel := self.bot.cache.get_guild_channel(channel_id):
                name = getattr(channel, "name", None)

            return f" {name or 'channel'} "

        text = USER_MENTION_RE.sub(user_name, text)
        text = CHANNEL_MENTION_RE.sub(channel_name, text)
        return text


# AiviA APasz

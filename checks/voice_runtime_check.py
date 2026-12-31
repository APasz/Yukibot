from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import hikari
import hikariwave
import pytest

from cmd_voice_common import (
    ActivePlayback,
    SpeechContent,
    SpeechToken,
    SpeechTokenKind,
    VoiceJob,
)
from cmd_voice_runtime import VoiceTTSRuntimeMixin


def _runtime() -> VoiceTTSRuntimeMixin:
    runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
    runtime._queue = asyncio.Queue()
    runtime._backlog_job_count = 0
    runtime._worker_task = None
    runtime._modmux = None
    return runtime


def _job(message_id: int) -> VoiceJob:
    return VoiceJob(
        hikari.Snowflake(1),
        hikari.Snowflake(message_id),
        SpeechContent((SpeechToken("hello", SpeechTokenKind.TEXT),)),
        "en",
        None,
    )


def _playback_runtime() -> VoiceTTSRuntimeMixin:
    runtime = _runtime()
    runtime.bot = hikari.GatewayBot("MTIz.test.test", banner=None, logs=None, suppress_optimization_warning=True)
    runtime._music_active_channel_provider = None
    runtime._music_duck_handler = None
    return runtime


def _playback(job: VoiceJob) -> ActivePlayback:
    return ActivePlayback(
        jobs=(job,),
        text="hello",
        connection=Mock(spec=hikariwave.VoiceConnection),
        source=Mock(spec=hikariwave.AudioSource),
        begin_timeout_seconds=1.0,
        timeout_seconds=1.0,
        expected_duration_seconds=1.0,
    )


def test_voice_server_failures_keep_longer_cooldown_when_wrapped() -> None:
    runtime = _runtime()
    error = hikariwave.ServerError("discovery failed")
    wrapped = hikariwave.GatewayError("voice connection failed")
    wrapped.__cause__ = error
    for failure in (error, wrapped):
        assert runtime._voice_connect_failure_reason(failure) == ("voice_server_error", 90.0)
    assert runtime._voice_connect_failure_reason(TimeoutError()) == ("connect_timeout", 20.0)


@pytest.mark.parametrize("ducked", [False, True])
@pytest.mark.parametrize("begins, fails", [(False, True), (True, True), (True, False)])
def test_playback_captures_events_during_and_after_submission(ducked: bool, begins: bool, fails: bool) -> None:
    async def run() -> None:
        runtime = _playback_runtime()
        job = _job(1)
        manager = runtime.bot.event_manager
        connection = Mock(spec=hikariwave.VoiceConnection)
        source = Mock(spec=hikariwave.AudioSource)

        async def emit(kind: type[hikariwave.AudioEvent], audio: hikariwave.AudioSource) -> None:
            event = Mock(spec=kind, guild_id=job.guild_id, audio=audio, error=ValueError("no frames"))
            event.dispatches.return_value = kind.dispatches()
            await manager.dispatch(event, return_tasks=True)

        async def submit(*_args: object) -> object:
            await emit(hikariwave.AudioEndEvent, Mock(spec=hikariwave.AudioSource))
            await emit(hikariwave.AudioBeginEvent if begins else hikariwave.AudioErrorEvent, source)
            return (connection, source) if ducked else Mock(success=True)

        if ducked:
            runtime._music_duck_handler = AsyncMock(side_effect=submit)
        else:
            connection.player.add_queue = AsyncMock(side_effect=submit)
        with (
            patch.object(runtime, "_ensure_connection", new_callable=AsyncMock, return_value=connection),
            patch.object(runtime, "_synth_text", new_callable=AsyncMock, return_value=b"wave"),
            patch("cmd_voice_runtime.hikariwave.BufferAudioSource", return_value=source),
        ):
            playback = await runtime._enqueue_job_batch([job])
            assert playback is not None and playback.monitor_task is not None
            if begins:
                await emit(hikariwave.AudioErrorEvent if fails else hikariwave.AudioEndEvent, source)
            await asyncio.wait_for(playback.monitor_task, timeout=0.5)
        assert playback.done_event.is_set()
        assert (playback.started_at is not None) == begins
        assert not manager.get_listeners(hikariwave.AudioEvent)
        connection.player.stop.assert_not_called()

    asyncio.run(run())


def test_queue_rejection_closes_the_event_stream() -> None:
    async def run() -> None:
        runtime = _playback_runtime()
        connection = Mock(spec=hikariwave.VoiceConnection)
        connection.player.add_queue = AsyncMock(return_value=Mock(success=False, reason="full"))
        with (
            patch.object(runtime, "_ensure_connection", new_callable=AsyncMock, return_value=connection),
            patch.object(runtime, "_synth_text", new_callable=AsyncMock, return_value=b"wave"),
            patch("cmd_voice_runtime.hikariwave.BufferAudioSource"),
        ):
            assert await runtime._enqueue_job_batch([_job(1)]) is None
        assert not runtime.bot.event_manager.get_listeners(hikariwave.AudioEvent)

    asyncio.run(run())


def test_worker_cancellation_accounts_for_every_job_already_collected() -> None:
    async def exercise() -> None:
        runtime = _runtime()
        runtime._try_enqueue_job(_job(1))
        runtime._try_enqueue_job(_job(2))
        collecting_third = asyncio.Event()
        get_job = runtime._queue.get
        get_count = 0

        async def watched_get() -> VoiceJob:
            nonlocal get_count
            get_count += 1
            if get_count == 3:
                collecting_third.set()
            return await get_job()

        with patch.object(runtime._queue, "get", side_effect=watched_get):
            worker = asyncio.create_task(runtime._worker_loop())
            try:
                await asyncio.wait_for(collecting_third.wait(), timeout=1)
            finally:
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker
        runtime._drop_queued_jobs()
        await asyncio.wait_for(runtime._queue.join(), timeout=0.1)
        assert runtime._backlog_job_count == 0

    asyncio.run(exercise())


def test_cancelling_a_playback_wait_preserves_queue_accounting() -> None:
    async def exercise() -> None:
        runtime = _runtime()
        job = _job(1)
        runtime._try_enqueue_job(job)
        fetched = asyncio.Event()
        get_job = runtime._queue.get

        async def watched_get() -> VoiceJob:
            result = await get_job()
            fetched.set()
            return result

        async def cancel_wait(*args: object, **kwargs: object) -> None:
            await fetched.wait()
            raise asyncio.CancelledError

        with (
            patch.object(runtime._queue, "get", side_effect=watched_get),
            patch("cmd_voice_runtime.asyncio.wait", side_effect=cancel_wait),
        ):
            with pytest.raises(asyncio.CancelledError):
                await runtime._await_job_or_playback(_playback(job))
        assert runtime._drop_queued_jobs() == 1
        await asyncio.wait_for(runtime._queue.join(), timeout=0.1)
        assert runtime._backlog_job_count == 0

    asyncio.run(exercise())


def test_worker_failure_releases_playback_jobs_and_monitor_tasks() -> None:
    async def exercise() -> None:
        runtime = _runtime()
        job = _job(1)
        runtime._try_enqueue_job(job)
        playback = _playback(job)

        async def monitor_playback() -> None:
            await asyncio.Event().wait()

        monitor = asyncio.create_task(monitor_playback())
        playback.monitor_task = monitor
        try:
            with (
                patch.object(runtime, "_QUEUE_BATCH_WINDOW_SECONDS", 0.0),
                patch.object(runtime, "_enqueue_job_batch", new_callable=AsyncMock, return_value=playback),
                patch.object(runtime, "_buffer_jobs_until_tail", side_effect=RuntimeError("playback wait failed")),
            ):
                with pytest.raises(RuntimeError, match="playback wait failed"):
                    await runtime._worker_loop()
            assert monitor.done()
            await asyncio.wait_for(runtime._queue.join(), timeout=0.1)
            assert runtime._backlog_job_count == 0
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)

    asyncio.run(exercise())


def test_close_cleans_up_after_a_failed_worker_and_allows_restart() -> None:
    async def exercise() -> None:
        runtime = _runtime()
        runtime._enabled = False
        runtime._try_enqueue_job(_job(1))
        mux = Mock(aclose=AsyncMock())
        runtime._modmux = mux

        async def failed_worker() -> None:
            raise RuntimeError("worker crashed")

        runtime._worker_task = asyncio.create_task(failed_worker())
        await asyncio.gather(runtime._worker_task, return_exceptions=True)
        with (
            patch.object(runtime, "_validate_voice", new_callable=AsyncMock),
            patch.object(runtime, "_validate_variant", new_callable=AsyncMock),
        ):
            try:
                await runtime.setup()
                assert runtime._worker_task is not None
                assert not runtime._worker_task.done()
                mux.aclose.assert_awaited_once()
                assert runtime._modmux is None
                assert runtime._backlog_job_count == 0
                await asyncio.wait_for(runtime._queue.join(), timeout=0.1)
            finally:
                await runtime.close()

    asyncio.run(exercise())


def test_cancelling_close_waits_for_owned_cleanup_and_propagates_cancellation() -> None:
    async def exercise() -> None:
        runtime = _runtime()
        runtime._try_enqueue_job(_job(1))
        stopping = asyncio.Event()
        finish_cleanup = asyncio.Event()

        async def worker() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                stopping.set()
                await finish_cleanup.wait()

        mux = Mock(aclose=AsyncMock())
        runtime._modmux = mux
        runtime._worker_task = asyncio.create_task(worker())
        await asyncio.sleep(0)
        closing = asyncio.create_task(runtime.close())
        try:
            await asyncio.wait_for(stopping.wait(), timeout=1)
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
        finally:
            finish_cleanup.set()
            with pytest.raises(asyncio.CancelledError):
                await closing
        mux.aclose.assert_awaited_once()
        assert runtime._modmux is None
        assert runtime._worker_task is None
        assert runtime._backlog_job_count == 0
        await asyncio.wait_for(runtime._queue.join(), timeout=0.1)

    asyncio.run(exercise())

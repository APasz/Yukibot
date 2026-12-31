import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch

import hikari
import hikariwave

from cmd_music import ConfiguredYouTubeAudioSource, GuildMusicSession, MusicService, PipeAudioSource


class MusicSourceTests(IsolatedAsyncioTestCase):
    async def test_metadata_and_media_share_options_and_refresh_duration(self) -> None:
        url = "https://example.invalid/video"
        media_url = "https://example.invalid/audio"
        with patch("cmd_music.YT") as client:
            extract = client.return_value.__enter__.return_value.extract_info
            extract.side_effect = [
                {"title": "Sample", "duration": 0},
                {"url": media_url, "duration": 12, "http_headers": {"Accept": "audio/*", "invalid": 42}},
            ]
            source = ConfiguredYouTubeAudioSource(
                url, cookiefile=Path("cookies.txt"), extractor_args={"player_client": ("web",)},
            )
            self.assertEqual((await source.resolve_metadata())["title"], "Sample")
            self.assertIsNone(source.duration)
            audio = await source.resolve()
            self.assertEqual(audio.content, media_url)
            self.assertEqual(source.duration, 12.0)
            self.assertEqual(audio.headers, {"Accept": "audio/*"})

        self.assertEqual(extract.call_args_list, [call(url, download=False)] * 2)
        metadata, media = (invocation.args[0] for invocation in client.call_args_list)
        self.assertTrue(metadata["simulate"])
        self.assertFalse(media["extract_flat"])
        for options in (metadata, media):
            self.assertEqual(options["cookiefile"], "cookies.txt")
            self.assertEqual(options["extractor_args"], {"youtube": {"player_client": ["web"]}})

    def test_invalid_media_times_are_ignored(self) -> None:
        for value in (True, 0, -1, float("nan"), float("inf"), 10**400):
            self.assertIsNone(ConfiguredYouTubeAudioSource._positive_seconds(value))

    async def test_invalid_media_url_preserves_existing_metadata(self) -> None:
        with patch("cmd_music.YT") as client:
            client.return_value.__enter__.return_value.extract_info.side_effect = [
                {"duration": 10}, {"url": None, "duration": 20},
            ]
            source = ConfiguredYouTubeAudioSource("https://example.invalid/video")
            await source.resolve_metadata()
            with self.assertRaisesRegex(ValueError, "playable media URL"):
                await source.resolve_media()
            self.assertIsNone(source.url_media)
            self.assertEqual(source.duration, 10)

    async def test_pipe_skips_opus_probe_and_keeps_path(self) -> None:
        source = PipeAudioSource("test.wav", duration=0.5, name="overlay")
        self.assertEqual(source.bitrate, hikariwave.Config().bitrate)
        self.assertEqual((await source.resolve()).content, "test.wav")
        self.assertEqual(source.duration, 0.5)


class MusicSessionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = Mock(spec=hikariwave.VoiceClient)
        self.service = MusicService(Mock(spec=hikari.GatewayBot), self.client)
        self.guild = hikari.Snowflake(1)
        self.session = GuildMusicSession(self.guild, hikari.Snowflake(2))
        self.service._sessions[self.guild] = self.session
        self.track = await self.service._build_track("https://example.invalid/song", hikari.Snowflake(3))
        self.session.tracks.append(self.track)
        connection = self.client.get_connection.return_value
        connection.channel_id = self.session.channel_id
        connection.config.max_queue = None
        self.player = connection.player
        self.player.current = self.track.audio_source
        self.player.elapsed = 10.0
        self.player.stop = AsyncMock()
        self.service._ffmpeg_path = "ffmpeg"

    async def test_repeated_interruptions_keep_the_original_end_time(self) -> None:
        track = replace(self.track, total_duration_seconds=60.0)
        with patch.object(self.service, "_create_pipe_source", new_callable=AsyncMock) as pipe:
            for offset in (25.0, 40.0, 53.0):
                self.assertTrue(self.service._should_resume_track(track, offset, 0.0))
                track = await self.service._build_resumed_track(
                    track, track.source_text, seek_seconds=offset, message_id=hikari.Snowflake(4),
                )
                self.assertEqual(pipe.await_args.kwargs["duration"], 60.0 - offset)
        self.assertFalse(self.service._should_resume_track(track, 53.0, 7.0))

    async def test_skipped_source_clears_music_queue(self) -> None:
        event = Mock(spec=hikariwave.AudioErrorEvent, guild_id=self.guild, audio=self.track.audio_source)
        await self.service.on_audio_end(event)
        self.client.disconnect.assert_awaited_once_with(guild_id=self.guild)
        self.assertIsNone(self.service.session(self.guild))

    async def test_cleanup_preserves_newly_queued_track(self) -> None:
        event = Mock(spec=hikariwave.AudioEndEvent, guild_id=self.guild, audio=self.track.audio_source)
        other = await self.service._build_track("https://example.invalid/next", hikari.Snowflake(4))
        with patch.object(self.service, "_cleanup_generated_source", side_effect=lambda _: self.session.tracks.append(other)):
            await self.service.on_audio_end(event)
        self.client.disconnect.assert_not_awaited()
        self.assertIs(self.session.current_track(), other)

    async def test_failed_enqueue_preserves_queue(self) -> None:
        self.player.add_queue = AsyncMock(side_effect=RuntimeError("Player closed"))
        with self.assertRaisesRegex(RuntimeError, "Player closed"):
            await self.service.enqueue(self.guild, self.session.channel_id, self.track.source_text, requestor_id=3)
        self.assertEqual(list(self.session.tracks), [self.track])
        self.client.disconnect.assert_not_awaited()

    async def test_channel_conflict_preserves_other_voice_playback(self) -> None:
        self.service._sessions.clear()
        with self.assertRaisesRegex(RuntimeError, "already active"):
            await self.service.enqueue(self.guild, 5, self.track.source_text, requestor_id=3)
        self.client.disconnect.assert_not_awaited()
        self.assertIsNone(self.service.session(self.guild))

    async def test_full_queue_prevents_partial_replacement(self) -> None:
        self.client.get_connection.return_value.config.max_queue = 1
        with patch("cmd_music.wav_audio_duration_seconds", return_value=2.0):
            self.assertIsNone(await self.service.duck_tts_playback(self.guild, 4, b"test"))
        self.player.stop.assert_not_awaited()
        self.assertIs(self.session.current_track(), self.track)

    async def test_failed_queue_rebuild_restores_playback_and_releases_generated_sources(self) -> None:
        overlay, continuation, restored = Mock(), Mock(), Mock()
        self.player.add_queue_bulk = AsyncMock(side_effect=[RuntimeError("Player busy"), Mock(success=True)])
        with (
            patch("cmd_music.wav_audio_duration_seconds", return_value=2.0),
            patch.object(self.service, "_create_pipe_source", side_effect=[overlay, continuation, restored]),
            patch.object(self.service, "_cleanup_generated_source") as cleanup,
            self.assertRaisesRegex(RuntimeError, "Player busy"),
        ):
            await self.service.duck_tts_playback(self.guild, 4, b"test")
        self.assertEqual(cleanup.await_args_list, [call(overlay), call(continuation), call(self.track.audio_source)])
        self.assertEqual(self.session.current_track().seek_seconds, 10.0)
        self.assertIs(self.session.current_track().audio_source, restored)
        self.client.disconnect.assert_not_awaited()

    async def test_repeated_duck_replaces_only_the_interrupted_track(self) -> None:
        other = await self.service._build_track("https://example.invalid/next", hikari.Snowflake(4))
        self.session.tracks.append(other)
        self.player.add_queue_bulk = AsyncMock(return_value=Mock(success=True))
        first, continuation, second, resumed = Mock(), Mock(), Mock(), Mock()
        with (
            patch("cmd_music.wav_audio_duration_seconds", return_value=2.0),
            patch.object(self.service, "_create_pipe_source", side_effect=[first, continuation, second, resumed]),
            patch.object(self.service, "_cleanup_generated_source") as cleanup,
        ):
            await self.service.duck_tts_playback(self.guild, 4, b"test")
            self.player.current = first
            self.player.elapsed = 1.0
            await self.service.duck_tts_playback(self.guild, 5, b"test")
        self.assertEqual([t.audio_source for t in self.session.tracks], [second, resumed, other.audio_source])
        self.assertEqual([t.seek_seconds for t in self.session.tracks], [11.0, 13.0, 0.0])
        self.assertEqual(cleanup.await_args_list, [call(self.track.audio_source), call(first), call(continuation)])

    async def test_unsupported_pipes_fail_before_allocating_resources(self) -> None:
        with (
            patch("cmd_music.os.mkfifo", None, create=True),
            patch("cmd_music.tempfile.mkdtemp") as create_directory,
            self.assertRaisesRegex(NotImplementedError, "POSIX named pipes"),
        ):
            await self.service._create_pipe_source(name="overlay", duration=2.0, writer=AsyncMock())
        create_directory.assert_not_called()

    async def test_cancelled_writer_kills_and_reaps_unresponsive_child(self) -> None:
        process = Mock(spec=asyncio.subprocess.Process, returncode=None)
        process.communicate.side_effect = asyncio.CancelledError
        process.wait.side_effect = [TimeoutError, -9]
        with TemporaryDirectory() as tmp, patch("cmd_music.asyncio.create_subprocess_exec", return_value=process):
            directory = Path(tmp) / "pipe"
            directory.mkdir()
            pipe = directory / "test.wav"
            pipe.touch()
            with self.assertRaises(asyncio.CancelledError):
                await self.service._run_ffmpeg_writer(["ffmpeg"], directory, pipe)
            self.assertFalse(directory.exists())
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.await_count, 2)

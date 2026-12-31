from __future__ import annotations

import io
import wave
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

import hikari
import hikariwave

from voice_common import cached_user_voice_channel, cached_voice_channel_occupants, wav_audio_duration_seconds


class VoiceCommonTests(IsolatedAsyncioTestCase):
    async def test_voice_client_subscribes_and_closes_offline(self) -> None:
        bot = hikari.GatewayBot("MTIz.test.test", banner=None, logs=None, suppress_optimization_warning=True)
        client = hikariwave.VoiceClient(bot)
        try:
            self.assertIsNone(client.get_connection(guild_id=hikari.Snowflake(1)))
            self.assertTrue(bot.get_listeners(hikari.VoiceStateUpdateEvent))
        finally:
            await client.close()
        self.assertFalse(bot.get_listeners(hikari.VoiceStateUpdateEvent))

    async def test_silent_wav_resolves_with_matching_duration(self) -> None:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(bytes(4000))
        wav = buffer.getvalue()
        duration = wav_audio_duration_seconds(wav)
        self.assertEqual(duration, 0.25)
        source = hikariwave.BufferAudioSource(wav, duration=duration)
        self.assertEqual((await source.resolve()).content, wav)
        self.assertEqual(source.duration, duration)
        self.assertIsNone(wav_audio_duration_seconds(b"invalid"))

    def test_cached_channel_excludes_bot_and_departing_user(self) -> None:
        bot = Mock(spec=hikari.GatewayBot)
        bot.get_me.return_value.id = hikari.Snowflake(3)
        bot.cache.get_voice_state.return_value.channel_id = hikari.Snowflake(2)
        bot.cache.get_voice_states_view_for_channel.return_value = {3: Mock(), 4: Mock(), 5: Mock()}
        self.assertEqual(cached_user_voice_channel(bot, 1, 4), 2)
        self.assertEqual(cached_voice_channel_occupants(bot, 1, 2, exclude_user_id=4), [5])
        bot.cache.get_voice_state.return_value = None
        self.assertIsNone(cached_user_voice_channel(bot, 1, 4))

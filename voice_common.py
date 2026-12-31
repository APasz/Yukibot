from __future__ import annotations

import io
import wave

import hikari


def cached_user_voice_channel(
    bot: hikari.GatewayBot,
    guild_id: hikari.Snowflakeish,
    user_id: hikari.Snowflakeish,
) -> hikari.Snowflake | None:
    voice_state = bot.cache.get_voice_state(hikari.Snowflake(guild_id), hikari.Snowflake(user_id))
    if voice_state is None or voice_state.channel_id is None:
        return None
    return hikari.Snowflake(voice_state.channel_id)


def cached_voice_channel_occupants(
    bot: hikari.GatewayBot,
    guild_id: hikari.Snowflakeish,
    channel_id: hikari.Snowflakeish,
    *,
    exclude_user_id: hikari.Snowflakeish | None = None,
) -> list[hikari.Snowflake]:
    me = bot.get_me()
    excluded_user = hikari.Snowflake(exclude_user_id) if exclude_user_id is not None else None

    occupants: list[hikari.Snowflake] = []
    for user_id in bot.cache.get_voice_states_view_for_channel(
        hikari.Snowflake(guild_id),
        hikari.Snowflake(channel_id),
    ):
        user = hikari.Snowflake(user_id)
        if me and user == me.id:
            continue
        if excluded_user is not None and user == excluded_user:
            continue
        occupants.append(user)
    return occupants


def wav_audio_duration_seconds(audio: bytes) -> float | None:
    if not audio:
        return None

    try:
        with wave.open(io.BytesIO(audio), "rb") as stream:
            frames = stream.getnframes()
            frame_rate = stream.getframerate()
    except (wave.Error, EOFError):
        return None

    if frames < 0 or frame_rate <= 0:
        return None
    return frames / frame_rate

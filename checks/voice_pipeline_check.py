from __future__ import annotations

import asyncio
import io
import re
import wave
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Literal
from unittest.mock import AsyncMock, Mock, patch

import emoji
import hikari
import pytest

from _async_utils import run_blocking
from cmd_voice_common import (
    EMOJI_TAG_RE,
    SUBSTITUTION_TOKEN_RE,
    SUBSTITUTION_TOKEN_RES,
    PiperPythonVoiceRuntime,
    PronunciationFormat,
    PronunciationOverride,
    SpeechContent,
    SpeechToken,
    SpeechTokenKind,
    TextCorrectionCatalog,
    TextSubstitutionRule,
    UserVoiceSettings,
    VoiceJob,
    VoiceLinkRules,
)
from cmd_voice_core import VoiceTTSCoreMixin
from cmd_voice_runtime import VoiceTTSRuntimeMixin
from cmd_voice_service import VoiceTTSService
from cmd_voice_synthesis import VoiceTTSSynthesis
from voice_links import render_voice_link_template
from voice_speech import SpeechNormalisationContext, SpeechNormaliser


def _normaliser(catalog: TextCorrectionCatalog, *, limit: int = VoiceTTSService._MAX_SPOKEN_CHARS) -> SpeechNormaliser:
    return SpeechNormaliser(
        corrections=catalog,
        link_rules=VoiceLinkRules(),
        supports_ipa=lambda _: True,
        max_spoken_chars=limit,
        fuzzy_autocorrect_min_len=VoiceTTSService._FUZZY_AUTOCORRECT_MIN_LEN,
        preview_chars=VoiceTTSService._LOG_PREVIEW_CHARS,
    )


def _context() -> SpeechNormalisationContext:
    return SpeechNormalisationContext(
        source_user_id=None,
        selected_voice="test-voice",
        pronunciations={},
        substitutions={},
        fuzzy_autocorrect_enabled=True,
    )


def test_normalisation_runs_independently_with_explicit_override_precedence() -> None:
    normaliser = _normaliser(TextCorrectionCatalog(slang={"egg": TextSubstitutionRule("egg", "global")}))
    context = replace(
        _context(),
        pronunciations={"egg": PronunciationOverride(PronunciationFormat.IPA, "ɛg")},
        substitutions={"egg": TextSubstitutionRule("egg", "user")},
    )

    assert normaliser.normalise("**egg** :skull: :skull:", context).render() == "bold [[ɛg]] skull x2"
    assert normaliser.normalise("egg", replace(context, pronunciations={})).render() == "user"
    assert normaliser.normalise("egg", _context()).render() == "global"


def test_normalisation_never_splits_an_emoji_repeat_at_the_limit() -> None:
    normaliser = _normaliser(TextCorrectionCatalog(), limit=7)
    speech = normaliser.normalise("hi :skull: :skull:", _context())

    assert speech.render() == "hi"
    assert speech.tokens[0].kind is SpeechTokenKind.TEXT
    assert normaliser.normalise("abcdefgh", _context()).render() == "abcdefg"


@pytest.mark.parametrize("scope", ["personal", "slang", "typos", "pronunciation"])
@pytest.mark.parametrize(
    ("source", "text", "expected"),
    [
        ("café", "(cafe\u0301!)", "(spoken!)"),
        ("strasse", "(straße!)", "(spoken!)"),
        ("οσ", "(ος!)", "(spoken!)"),
        ("привет", "(привет!)", "(spoken!)"),
        ("مَرْحَبًا", "«مَرْحَبًا!»", "«spoken!»"),
        ("नमस्ते", "(नमस्ते!)", "(spoken!)"),
        ("می\u200cروم", "(می\u200cروم!)", "(spoken!)"),
        ("क्\u200dष", "(क्\u200dष!)", "(spoken!)"),
        ("こんにちは", "「こんにちは！」", "「spoken！」"),
        ("don’t", "(don’t!)", "(spoken!)"),
        ("well‑known", "(well‑known!)", "(spoken!)"),
        ("<3", "<3", "spoken"),
        ("w/", "w/", "spoken"),
        ("w/", "(w/!)", "(spoken!)"),
        ("c++", "「c++！」", "「spoken！」"),
        ("<3", "(<3!)", "(spoken!)"),
        ("foo.bar", "(foo.bar!)", "(spoken!)"),
        ("end.", "(end.)", "(spoken)"),
        (r"¯\_(ツ)_/¯", r"¯\_(ツ)_/¯", "spoken"),
        (r"¯\_(ツ)_/¯", r"hello ¯\_(ツ)_/¯ bye", "hello spoken bye"),
    ],
)
def test_unicode_rules_share_matching_and_preserve_punctuation(
    scope: Literal["personal", "slang", "typos", "pronunciation"], source: str, text: str, expected: str
) -> None:
    rule = TextSubstitutionRule(source, "spoken")
    rules = {source: rule}
    catalog = TextCorrectionCatalog(slang=rules if scope == "slang" else {}, typos=rules if scope == "typos" else {})
    context = replace(
        _context(),
        substitutions=rules if scope == "personal" else {},
        pronunciations={source: PronunciationOverride(PronunciationFormat.TEXT, "spoken")}
        if scope == "pronunciation"
        else {},
        fuzzy_autocorrect_enabled=False,
    )
    assert _normaliser(catalog).normalise(text, context).render() == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("_hello_", "italic hello"),
        (r"\_hello_", r"\_hello_"),
        (r"_hello\_", r"_hello\_"),
    ],
)
def test_underscore_italics_preserve_escaped_delimiters(text: str, expected: str) -> None:
    assert _normaliser(TextCorrectionCatalog()).normalise(text, _context()).render() == expected


@pytest.mark.parametrize(
    ("source", "text"),
    [("cafe", "cafe\u0301"), ("ب", "بَ"), ("東京", "東京都"), ("café", "café,other")],
)
def test_unicode_rules_preserve_marks_and_require_a_whole_token(source: str, text: str) -> None:
    context = replace(_context(), substitutions={source: TextSubstitutionRule(source, "spoken")})

    assert _normaliser(TextCorrectionCatalog()).normalise(text, context).render() == text


@pytest.mark.parametrize(
    ("shared", "expected"),
    [(False, "specific general general accented café"), (True, "specific GENERAL general accented café")],
)
def test_unicode_case_sensitive_rule_precedes_casefolded_rule(shared: bool, expected: str) -> None:
    rules = {
        "strasse": TextSubstitutionRule("strasse", "general"),
        "Straße": TextSubstitutionRule("Straße", "specific", case_sensitive=True),
        "Café": TextSubstitutionRule("Café", "accented", case_sensitive=True),
    }
    context = replace(_context(), substitutions={} if shared else rules)
    catalog = TextCorrectionCatalog(slang=rules if shared else {})

    assert _normaliser(catalog).normalise("Straße STRASSE straße Cafe\u0301 café", context).render() == expected


@pytest.mark.parametrize("shared", [False, True])
def test_unicode_url_substitution_uses_canonical_identity(shared: bool) -> None:
    source = "https://example.com/café"
    rules = {source: TextSubstitutionRule(source, "coffee link")}
    context = replace(_context(), substitutions={} if shared else rules)
    catalog = TextCorrectionCatalog(slang=rules if shared else {})

    assert _normaliser(catalog).normalise("https://example.com/cafe\u0301", context).render() == "coffee link"


def test_symbol_rule_takes_precedence_over_its_word_fragment() -> None:
    context = replace(
        _context(),
        substitutions={"c": TextSubstitutionRule("c", "letter"), "c++": TextSubstitutionRule("c++", "language")},
    )

    assert _normaliser(TextCorrectionCatalog()).normalise("(c++!)", context).render() == "(language!)"


@pytest.mark.parametrize("text", ["café", "cafe\u0301", "рour", "ſans"])
def test_english_fuzzy_correction_does_not_remove_unicode_marks_or_change_scripts(text: str) -> None:
    catalog = TextCorrectionCatalog(fuzzy_targets=("cafe", "pour", "sans"))

    assert _normaliser(catalog).normalise(text, _context()).render() == text


def test_all_builtin_english_emoji_names_are_recognized() -> None:
    for entry in emoji.EMOJI_DATA.values():
        assert EMOJI_TAG_RE.fullmatch(entry["en"]) is not None, entry["en"]


@pytest.mark.parametrize(
    ("text", "source"),
    [("🇨🇮", "côte_d’ivoire"), ("🇨🇼", "curaçao"), ("🆎", "ab_button_(blood_type)"), ("#️⃣", "keycap_#")],
)
def test_unicode_and_symbol_emoji_aliases_support_overrides_and_repeats(text: str, source: str) -> None:
    context = replace(_context(), substitutions={source: TextSubstitutionRule(source, "spoken")})

    assert _normaliser(TextCorrectionCatalog()).normalise(text * 2, context).render() == "spoken x2"


def test_canonically_equivalent_emoji_aliases_merge_repeats() -> None:
    assert (
        _normaliser(TextCorrectionCatalog()).normalise(":Curaçao::Curac\u0327ao:", _context()).render()
        == "curaçao x2"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hi😭", "hi loudly crying face"),
        ("(😭)", "( loudly crying face )"),
        ("hi😭😭bye", "hi loudly crying face x2 bye"),
        ("東京😭大阪", "東京 loudly crying face 大阪"),
        ("hello<:sob:123456>", "hello sob"),
        ("12:30:45", "12:30:45"),
        ("hello:sob:", "hello:sob:"),
    ],
)
def test_real_emoji_and_custom_emoji_are_separated_from_adjacent_text(text: str, expected: str) -> None:
    assert _normaliser(TextCorrectionCatalog()).normalise(text, _context()).render() == expected


@pytest.mark.parametrize("prefix", ["-", "’", ")", "."])
def test_punctuation_heavy_token_matching_has_bounded_runtime(prefix: str) -> None:
    text = prefix * 16_000 + "a,b"
    for pattern in SUBSTITUTION_TOKEN_RES:
        pattern.fullmatch(text, timeout=0.1)
    assert SUBSTITUTION_TOKEN_RE.fullmatch(text, timeout=0.1) is None


def test_unicode_pronunciation_precedence_and_ipa_text_are_preserved() -> None:
    context = replace(
        _context(),
        pronunciations={"café": PronunciationOverride(PronunciationFormat.IPA, "kafe\u0301")},
        substitutions={"café": TextSubstitutionRule("café", "personal")},
    )
    catalog = TextCorrectionCatalog(slang={"café": TextSubstitutionRule("café", "shared")})

    assert _normaliser(catalog).normalise("(cafe\u0301!)", context).render() == "([[kafe\u0301]]!)"


def test_ipa_phonemes_are_protected_from_text_substitutions_and_expansions() -> None:
    context = replace(
        _context(),
        pronunciations={"word": PronunciationOverride(PronunciationFormat.IPA, "im")},
        substitutions={"im": TextSubstitutionRule("im", "personal")},
    )
    catalog = TextCorrectionCatalog(slang={"im": TextSubstitutionRule("im", "shared")})
    speech = _normaliser(catalog).normalise("(word!)", context)

    assert speech.render() == "([[im]]!)"
    assert speech.tokens[0].kind is SpeechTokenKind.PHONEMES


def test_speech_limit_does_not_cut_through_an_ipa_command() -> None:
    context = replace(_context(), pronunciations={"word": PronunciationOverride(PronunciationFormat.IPA, "im")})

    assert _normaliser(TextCorrectionCatalog(), limit=5).normalise("hi word", context).render() == "hi"


@pytest.mark.parametrize(
    ("replacement", "limit", "expected"),
    [("ae\u0301b", 2, "a"), ("ae\u0301b", 3, "ae\u0301"), ("a👩\u200d💻b", 3, "a"), ("नमस्ते", 3, "नम")],
)
def test_speech_limit_keeps_grapheme_clusters_intact(replacement: str, limit: int, expected: str) -> None:
    context = replace(_context(), substitutions={"word": TextSubstitutionRule("word", replacement)})

    assert _normaliser(TextCorrectionCatalog(), limit=limit).normalise("word", context).render() == expected


def test_voice_link_previews_and_speech_share_host_aliases_and_template_rendering() -> None:
    match = re.fullmatch(r"/(?P<title>.+)", "/some%20video-name")
    assert match is not None
    template = "link {host} {title_norm}"

    assert render_voice_link_template(template, "www.youtu.be", match) == "link youtube some video name"
    assert (
        VoiceTTSCoreMixin._render_link_rule_template(template, "www.youtu.be", match) == "link youtube some video name"
    )
    assert _normaliser(TextCorrectionCatalog()).describe_link("www.youtu.be", "/video") == "link youtube"


def test_async_normalisation_keeps_one_rule_snapshot_during_link_resolution() -> None:
    runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
    runtime._engine_kind = "espeak"
    runtime.voice = "test-voice"
    runtime.variant = None
    runtime._user_settings = {123: UserVoiceSettings(substitutions={"egg": TextSubstitutionRule("egg", "before")})}
    runtime._voice_link_rules = VoiceLinkRules()
    runtime._text_corrections = TextCorrectionCatalog()

    async def resolve_link(_: str) -> str:
        runtime._user_settings[123] = UserVoiceSettings(substitutions={"egg": TextSubstitutionRule("egg", "after")})
        runtime._text_corrections = TextCorrectionCatalog(slang={"egg": TextSubstitutionRule("egg", "new global")})
        return "example"

    with (
        patch.object(runtime, "_refresh_voice_link_rules_if_needed"),
        patch.object(runtime, "_mod_link_name", side_effect=resolve_link),
    ):
        speech = asyncio.run(runtime._normalise_for_speech_async("egg https://example.com", user_id=123))
        subsequent = runtime._normalise_for_speech("egg", user_id=123)

    assert speech.render() == "before mod example"
    assert subsequent.render() == "after"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_espeak_uses_stdin_and_reports_engine_failure(exit_code: int) -> None:
    synthesizer = VoiceTTSSynthesis.__new__(VoiceTTSSynthesis)
    synthesizer._engine_kind = "espeak"
    synthesizer._engine = "espeak-ng"
    process = SimpleNamespace(returncode=exit_code, communicate=AsyncMock(return_value=(b"wave", b"failed")))
    text = "--help; $(echo speech)"
    with patch(
        "cmd_voice_synthesis.asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=process
    ) as spawn:
        result = asyncio.run(synthesizer._synth_text(text, "en", None))

    assert result == (b"wave" if exit_code == 0 else b"")
    assert text not in spawn.call_args.args
    process.communicate.assert_awaited_once_with((text + "\n").encode())


def test_piper_speaker_map_handles_zero_numeric_strings_and_malformed_ids(tmp_path: Path) -> None:
    synthesizer = VoiceTTSSynthesis.__new__(VoiceTTSSynthesis)
    synthesizer._piper_config_cache = {}
    config_path = tmp_path / "voice.onnx.json"
    config_path.write_text(
        '{"speaker_id_map":{"Alice":0," Bob ":"2","Invalid":[],"Bool":true,"Fraction":1.5,"Negative":-1}}',
        encoding="utf-8",
    )
    with patch.object(synthesizer, "_piper_config_file", return_value=config_path):
        assert synthesizer._piper_speaker_id("voice", "ALICE") == 0
        assert synthesizer._piper_speaker_id("voice", "Bob") == 2
        for invalid in ("Invalid", "Bool", "Fraction", "Negative", "²"):
            assert synthesizer._piper_speaker_id("voice", invalid) is None
        assert synthesizer._piper_available_variants("voice") == ["0", "2", "Alice", "Bob"]
        assert set(synthesizer._piper_variant_details("voice")) == {"0", "2", "Alice", "Bob"}


def test_piper_cli_preserves_model_config_and_speaker_selection() -> None:
    synthesizer = VoiceTTSSynthesis.__new__(VoiceTTSSynthesis)
    synthesizer._engine_kind = "piper"
    synthesizer._engine = "piper"
    synthesizer._piper_python_loader = None
    synthesizer._piper_config_path = "/models/custom.json"
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"wave", b"")))
    with (
        patch.object(synthesizer, "_piper_model_path", return_value=Path("/models/custom.onnx")),
        patch.object(synthesizer, "_piper_speaker_id", return_value=3),
        patch(
            "cmd_voice_synthesis.asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=process
        ) as spawn,
    ):
        assert asyncio.run(synthesizer._synth_text("hello", "custom", "speaker")) == b"wave"

    assert spawn.call_args.args == (
        "piper",
        "--model",
        "/models/custom.onnx",
        "--output_file",
        "-",
        "--config",
        "/models/custom.json",
        "--speaker",
        "3",
    )
    process.communicate.assert_awaited_once_with(b"hello\n")


def test_repeated_cancellation_waits_for_synthesis_pipes_to_drain() -> None:
    async def exercise() -> None:
        started = asyncio.Event()
        killed = asyncio.Event()
        draining = asyncio.Event()
        drained = asyncio.Event()

        async def communicate(_: bytes) -> tuple[bytes, bytes]:
            started.set()
            await killed.wait()
            draining.set()
            await drained.wait()
            process.returncode = -9
            return b"", b""

        process = SimpleNamespace(
            returncode=None, communicate=AsyncMock(side_effect=communicate), kill=Mock(side_effect=killed.set)
        )
        with patch("cmd_voice_synthesis.asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=process):
            task = asyncio.create_task(
                VoiceTTSSynthesis._run_synthesis_process(("engine",), "hello", description="test")
            )
            await started.wait()
            task.cancel()
            await draining.wait()
            task.cancel()
            drained.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        process.kill.assert_called_once_with()
        process.communicate.assert_awaited_once_with(b"hello\n")
        assert process.returncode == -9

    asyncio.run(exercise())


def test_python_synthesis_produces_wav_without_discord_or_a_subprocess() -> None:
    def synthesize_wav(text: str, output: wave.Wave_write) -> None:
        assert text == "hello"
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(b"\x00\x01" * 8)

    synthesizer = VoiceTTSSynthesis.__new__(VoiceTTSSynthesis)
    runtime = PiperPythonVoiceRuntime(SimpleNamespace(synthesize_wav=synthesize_wav))
    with (
        patch.object(synthesizer, "_piper_speaker_id", return_value=None),
        patch.object(synthesizer, "_piper_python_voice", return_value=runtime),
    ):
        result = synthesizer._synth_text_piper_python("hello", "custom", None)

    with wave.open(io.BytesIO(result), "rb") as output:
        assert output.getnchannels() == 1
        assert output.getframerate() == 8000
        assert output.readframes(8) == b"\x00\x01" * 8


@pytest.mark.parametrize("audio", [b"", b"wave"])
def test_playback_only_queues_audio_after_successful_synthesis(audio: bytes) -> None:
    async def exercise() -> None:
        runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
        runtime._music_duck_handler = None
        runtime._music_active_channel_provider = None
        connection = SimpleNamespace(
            player=SimpleNamespace(add_queue=AsyncMock(return_value=SimpleNamespace(success=True)), queue=0)
        )
        speech = SpeechContent((SpeechToken("hello", SpeechTokenKind.TEXT),))
        job = VoiceJob(hikari.Snowflake(1), hikari.Snowflake(2), speech, "en", None)
        with (
            patch.object(runtime, "_ensure_connection", new_callable=AsyncMock, return_value=connection),
            patch.object(runtime, "_recover_stale_player_task"),
            patch.object(runtime, "_synth_text", new_callable=AsyncMock, return_value=audio) as synthesize,
            patch.object(runtime, "_monitor_playback", new_callable=AsyncMock),
            patch("cmd_voice_runtime.hikariwave.BufferAudioSource", return_value=Mock()) as source,
        ):
            playback = await runtime._enqueue_job_batch([job])
            synthesize.assert_awaited_once_with("hello", "en", None)
            if audio:
                assert playback is not None
                assert playback.jobs == (job,)
                assert playback.monitor_task is not None
                await playback.monitor_task
                source.assert_called_once_with(audio, name="tts-2")
                connection.player.add_queue.assert_awaited_once_with(source.return_value)
            else:
                assert playback is None
                source.assert_not_called()
                connection.player.add_queue.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize("targets", [("plane", "plans"), ("plans", "plane")])
def test_fuzzy_correction_keeps_an_exact_target(targets: tuple[str, ...]) -> None:
    normaliser = _normaliser(TextCorrectionCatalog(fuzzy_targets=targets))

    assert normaliser.normalise("plane", _context()).render() == "plane"


@pytest.mark.parametrize("url", ["https://[", "https://example.com／path"])
def test_malformed_links_do_not_break_speech_normalisation(url: str) -> None:
    normaliser = _normaliser(TextCorrectionCatalog())

    assert normaliser.normalise(f"try {url} next", _context()).render() == "try link next"
    runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
    runtime.voice = "test-voice"
    runtime._text_corrections = TextCorrectionCatalog()
    runtime._voice_link_rules = VoiceLinkRules()
    with (
        patch.object(runtime, "_refresh_voice_link_rules_if_needed"),
        patch.object(runtime, "_mod_link_name", new_callable=AsyncMock) as resolve_link,
    ):
        speech = asyncio.run(runtime._normalise_for_speech_async(f"try {url} next"))
    assert speech.render() == "try link next"
    resolve_link.assert_not_awaited()


@pytest.mark.parametrize("listening", [False, True])
def test_say_uses_the_same_voice_for_pronunciations_and_playback(listening: bool) -> None:
    runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
    runtime._engine_kind = "espeak"
    runtime.voice = "default"
    runtime.variant = None
    runtime._queue = asyncio.Queue()
    runtime._backlog_job_count = 0
    runtime._text_corrections = TextCorrectionCatalog()
    runtime._voice_link_rules = VoiceLinkRules()
    runtime._user_settings = {
        123: UserVoiceSettings(
            enabled=listening,
            voice="custom",
            pronunciations={
                voice: {"egg": PronunciationOverride(PronunciationFormat.TEXT, f"{voice} egg")}
                for voice in ("default", "custom")
            },
        )
    }

    async def resolve_link(_: str) -> str:
        runtime._user_settings[123].voice = "changed"
        return "example"

    async def exercise() -> None:
        with (
            patch.object(runtime, "_queue_preflight_reason", return_value=None),
            patch.object(runtime, "_refresh_voice_link_rules_if_needed"),
            patch.object(runtime, "_mod_link_name", side_effect=resolve_link),
        ):
            text, count = await runtime.queue_say(1, 2, "egg https://example.com", user_id=123)
        job = runtime._queue.get_nowait()
        selected_voice = "custom" if listening else "default"
        assert job.voice == selected_voice
        assert text == f"{selected_voice} egg mod example"
        assert count == 1
        runtime._queue.task_done()

    asyncio.run(exercise())


@pytest.mark.parametrize("voice", [None, "custom"])
def test_speech_without_a_user_still_applies_global_pronunciations(voice: str | None) -> None:
    runtime = VoiceTTSRuntimeMixin.__new__(VoiceTTSRuntimeMixin)
    runtime._engine_kind = "espeak"
    runtime.voice = "default"
    runtime._voice_link_rules = VoiceLinkRules()
    runtime._text_corrections = TextCorrectionCatalog(
        pronunciations={
            name: {"egg": PronunciationOverride(PronunciationFormat.TEXT, f"{name} egg")}
            for name in ("default", "custom")
        }
    )
    with patch.object(runtime, "_refresh_voice_link_rules_if_needed"):
        synchronous = runtime._normalise_for_speech("egg", voice=voice)
        asynchronous = asyncio.run(runtime._normalise_for_speech_async("egg", voice=voice))

    assert synchronous.render() == f"{voice or 'default'} egg"
    assert asynchronous == synchronous


def test_python_synthesis_finishes_owned_work_before_cancellation_returns() -> None:
    async def exercise() -> None:
        started = Event()
        release = Event()
        finished = Event()
        synthesizer = VoiceTTSSynthesis.__new__(VoiceTTSSynthesis)
        synthesizer._engine_kind = "piper"
        synthesizer._engine = "python"
        synthesizer._piper_python_loader = Mock()

        def synthesize(text: str, voice: str, variant: str | None) -> bytes:
            started.set()
            try:
                assert release.wait(timeout=2)
                return b"wave"
            finally:
                finished.set()

        with (
            patch.object(synthesizer, "_piper_model_path", return_value=Path("/model.onnx")),
            patch.object(synthesizer, "_synth_text_piper_python", side_effect=synthesize),
        ):
            task = asyncio.create_task(synthesizer._synth_text("hello", "custom", None))
            try:
                assert await run_blocking(started.wait, 1)
                task.cancel()
                done, _ = await asyncio.wait({task}, timeout=0.02)
                assert not done
                assert not finished.is_set()
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert await run_blocking(finished.wait, 1)

    asyncio.run(exercise())


def test_failed_process_communication_still_reaps_the_synthesis_child() -> None:
    process = SimpleNamespace(
        returncode=None,
        communicate=AsyncMock(side_effect=OSError("stream failed")),
        kill=Mock(),
        wait=AsyncMock(return_value=-9),
    )
    with patch("cmd_voice_synthesis.asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=process):
        with pytest.raises(OSError, match="stream failed"):
            asyncio.run(VoiceTTSSynthesis._run_synthesis_process(("engine",), "hello", description="test"))
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()

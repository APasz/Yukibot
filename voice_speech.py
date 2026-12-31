"""Speech text transforms with explicit inputs and no Discord runtime state."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import ClassVar

import emoji

from cmd_voice_common import (
    DISCORD_CUSTOM_EMOJI_RE,
    EMOJI_TAG_RE,
    SUBSTITUTION_TOKEN_RE,
    SUBSTITUTION_TOKEN_RES,
    TOKEN_RE,
    URL_RE,
    PronunciationFormat,
    PronunciationOverride,
    SpeechContent,
    SpeechToken,
    SpeechTokenKind,
    TextCorrectionCatalog,
    TextSubstitutionRule,
    VoiceLinkRules,
    log,
    normalise_voice_text_key,
    resolve_voice_text_rule_key,
    truncate_voice_text,
)
from discord_time import DISCORD_TIMESTAMP_RE
from voice_links import (
    parse_voice_link_url,
    render_voice_link_template,
    spoken_voice_link_host,
    voice_link_host_candidates,
)

DISCORD_HEADING_RE = re.compile(r"^(#{1,3}|-#)\s+(.*\S)\s*$", re.MULTILINE)
DISCORD_CODE_BLOCK_RE = re.compile(r"```(?:[^\s`]+\n)?(.*?)```", re.DOTALL)
DISCORD_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
DISCORD_SPOILER_RE = re.compile(r"\|\|(.+?)\|\|", re.DOTALL)
DISCORD_STRIKETHROUGH_RE = re.compile(r"~~(.+?)~~", re.DOTALL)
DISCORD_UNDERLINE_RE = re.compile(r"__(.+?)__", re.DOTALL)
DISCORD_TRIPLE_STAR_RE = re.compile(r"\*\*\*(.+?)\*\*\*", re.DOTALL)
DISCORD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
DISCORD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?![\s*])(.+?)(?<![\s*])\*(?!\*)", re.DOTALL)
DISCORD_ITALIC_UNDERSCORE_RE = re.compile(r"(?<![\w_\\])_(?![\s_])(.+?)(?<![\s_\\])_(?![\w_])", re.DOTALL)
NUMERIC_VALUE_RE = r"\d+(?:\.\d+)?"
COMPACT_UNIT_RE = re.compile(rf"^([^\w.]*)({NUMERIC_VALUE_RE})(km|m|s|h|d)([^\w]*)$", re.IGNORECASE)
SLASH_RATIO_RE = re.compile(rf"^([^\w.]*)({NUMERIC_VALUE_RE})/({NUMERIC_VALUE_RE})([^\w]*)$")
CURRENCY_AMOUNT_RE = re.compile(
    rf"(?<!\w)(?:(?P<prefix>[$£€Є¥₩₹])\s*(?P<prefix_value>{NUMERIC_VALUE_RE})|(?P<suffix_value>{NUMERIC_VALUE_RE})\s*(?P<suffix>[$£€Є¥₩₹]))(?!\w)"
)
WITH_SHORTHAND_RE = re.compile(r"^([^\w]*)(w/|w/o)([^\w]*)$", re.IGNORECASE)
DISCORD_FORMAT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (DISCORD_SPOILER_RE, "spoiler"),
    (DISCORD_STRIKETHROUGH_RE, "strikethrough"),
    (DISCORD_UNDERLINE_RE, "underline"),
    (DISCORD_TRIPLE_STAR_RE, "bold italic"),
    (DISCORD_BOLD_RE, "bold"),
    (DISCORD_ITALIC_STAR_RE, "italic"),
    (DISCORD_ITALIC_UNDERSCORE_RE, "italic"),
)


@dataclass(slots=True, frozen=True)
class SpokenQuantityForms:
    singular: str
    plural: str


@dataclass(slots=True, frozen=True)
class SpeechNormalisationContext:
    source_user_id: int | None
    selected_voice: str
    pronunciations: Mapping[str, PronunciationOverride]
    substitutions: Mapping[str, TextSubstitutionRule]
    fuzzy_autocorrect_enabled: bool


@dataclass(slots=True, frozen=True)
class SpeechNormaliser:
    """A snapshot of the rules and capabilities used for one speech request."""

    corrections: TextCorrectionCatalog
    link_rules: VoiceLinkRules
    supports_ipa: Callable[[str], bool]
    max_spoken_chars: int
    fuzzy_autocorrect_min_len: int
    preview_chars: int

    _COMPACT_UNIT_WORDS: ClassVar[dict[str, SpokenQuantityForms]] = {
        "km": SpokenQuantityForms("kilometer", "kilometers"),
        "m": SpokenQuantityForms("minute", "minutes"),
        "s": SpokenQuantityForms("second", "seconds"),
        "h": SpokenQuantityForms("hour", "hours"),
        "d": SpokenQuantityForms("day", "days"),
    }
    _CURRENCY_SYMBOL_WORDS: ClassVar[dict[str, SpokenQuantityForms]] = {
        "$": SpokenQuantityForms("dollar", "dollars"),
        "£": SpokenQuantityForms("pound", "pounds"),
        "€": SpokenQuantityForms("euro", "euros"),
        "Є": SpokenQuantityForms("euro", "euros"),
        "¥": SpokenQuantityForms("yen", "yen"),
        "₩": SpokenQuantityForms("won", "won"),
        "₹": SpokenQuantityForms("rupee", "rupees"),
    }

    def normalise(
        self,
        content: str,
        context: SpeechNormalisationContext,
        *,
        links_resolved: bool = False,
    ) -> SpeechContent:
        text = content.strip()
        if not text:
            return SpeechContent(())

        selected_voice = context.selected_voice
        pronunciations = context.pronunciations
        substitutions = context.substitutions
        fuzzy_autocorrect_enabled = context.fuzzy_autocorrect_enabled

        if not links_resolved:
            text = URL_RE.sub(lambda match: self.replace_link(match.group(0), substitutions=substitutions), text)
        text = self._replace_discord_formatting(text)
        text = DISCORD_CUSTOM_EMOJI_RE.sub(lambda m: f" :{m.group(1)}: ", text)
        text = emoji.demojize(text, language="en", delimiters=(" :", ": "))
        text = self._expand_currency_speech_text(text)

        spoken_tokens: list[SpeechToken] = []
        repeat_tag: str | None = None
        repeat_count = 0

        def flush_repeat() -> None:
            nonlocal repeat_tag
            nonlocal repeat_count
            if not repeat_tag:
                return
            label = self._emoji_tag_to_words(repeat_tag, selected_voice, pronunciations, substitutions)
            spoken_tokens.append(SpeechToken(label, SpeechTokenKind.EMOJI, repeat_count))
            repeat_tag = None
            repeat_count = 0

        for match in TOKEN_RE.finditer(text):
            token = match.group()
            if EMOJI_TAG_RE.fullmatch(token):
                token = normalise_voice_text_key(token)
                if token == repeat_tag:
                    repeat_count += 1
                else:
                    flush_repeat()
                    repeat_tag = token
                    repeat_count = 1
                continue

            flush_repeat()
            token_kind = SpeechTokenKind.TEXT
            if pronunciations:
                token, token_kind = self._apply_pronunciation_token(token, selected_voice, pronunciations)
            if token_kind is not SpeechTokenKind.PHONEMES:
                if substitutions:
                    token = self._apply_substitution_token(token, substitutions)
                token = self._expand_compact_speech_token(token)
                token = self._apply_substitution_token(token, self.corrections.slang, match_case=True)
                token = self._apply_substitution_token(token, self.corrections.typos, match_case=True)
                token = self._expand_common_shorthand_token(token)
                if fuzzy_autocorrect_enabled:
                    token = self._apply_fuzzy_typo_correction(token)
            clean = re.sub(r"\s+", " ", token).strip()
            if clean:
                spoken_tokens.append(SpeechToken(clean, token_kind))

        flush_repeat()

        tokens = self._truncate_speech_tokens(spoken_tokens)
        if not tokens:
            return SpeechContent(())
        return SpeechContent(tokens)

    @classmethod
    def _expand_compact_speech_token(cls, token: str) -> str:
        if match := COMPACT_UNIT_RE.fullmatch(token):
            lead, raw_value, raw_unit, tail = match.groups()
            forms = cls._COMPACT_UNIT_WORDS[raw_unit.lower()]
            return f"{lead}{raw_value} {cls._quantity_label(raw_value, forms)}{tail}"

        if match := SLASH_RATIO_RE.fullmatch(token):
            lead, left, right, tail = match.groups()
            return f"{lead}{left} out of {right}{tail}"

        return token

    @classmethod
    def _expand_currency_speech_text(cls, text: str) -> str:
        def replace(match: re.Match[str]) -> str:
            symbol = match.group("prefix") or match.group("suffix")
            raw_value = match.group("prefix_value") or match.group("suffix_value")
            if symbol is None or raw_value is None:
                return match.group(0)
            forms = cls._CURRENCY_SYMBOL_WORDS.get(symbol)
            if forms is None:
                return match.group(0)
            return f"{raw_value} {cls._quantity_label(raw_value, forms)}"

        return CURRENCY_AMOUNT_RE.sub(replace, text)

    @staticmethod
    def _quantity_label(raw_value: str, forms: SpokenQuantityForms) -> str:
        try:
            numeric_value = Decimal(raw_value)
        except InvalidOperation:
            return forms.plural
        return forms.singular if numeric_value == 1 else forms.plural

    @staticmethod
    def _expand_common_shorthand_token(token: str) -> str:
        if match := WITH_SHORTHAND_RE.fullmatch(token):
            lead, raw_core, tail = match.groups()
            core = raw_core.lower()
            replacement = "with" if core == "w/" else "without"
            return f"{lead}{replacement}{tail}"
        return token

    @classmethod
    def _replace_discord_formatting(cls, text: str) -> str:
        text = DISCORD_TIMESTAMP_RE.sub(" time code ", text)
        text = DISCORD_HEADING_RE.sub(lambda match: cls._replace_heading(match), text)
        text = DISCORD_CODE_BLOCK_RE.sub(lambda match: cls._markdown_replacement("code block", match), text)
        text = DISCORD_INLINE_CODE_RE.sub(lambda match: cls._markdown_replacement("code", match), text)

        for pattern, label in DISCORD_FORMAT_REPLACEMENTS:
            text = pattern.sub(
                lambda match, replacement_label=label: cls._markdown_replacement(replacement_label, match), text
            )
        return text

    @staticmethod
    def _markdown_replacement(label: str, match: re.Match[str]) -> str:
        inner = re.sub(r"\s+", " ", match.group(1)).strip()
        if not inner:
            return " "
        return f" {label} {inner} "

    @staticmethod
    def _replace_heading(match: re.Match[str]) -> str:
        marker = match.group(1)
        body = re.sub(r"\s+", " ", match.group(2)).strip()
        if not body:
            return " "
        label = {
            "-#": "subtext",
            "#": "heading",
            "##": "heading 2",
            "###": "heading 3",
        }[marker]
        return f" {label} {body} "

    def replace_link(
        self,
        raw_url: str,
        *,
        substitutions: Mapping[str, TextSubstitutionRule] | None = None,
    ) -> str:
        trimmed_url = raw_url.rstrip(".,!?;:")
        if not trimmed_url:
            return " "
        if substituted := self.url_substitution_target(trimmed_url, substitutions=substitutions):
            return f" {substituted} "

        parsed = parse_voice_link_url(trimmed_url)
        if parsed is None or not (hostname := parsed.hostname):
            return " link "

        spoken = self.describe_link(hostname, parsed.path)
        return f" {spoken} "

    def url_substitution_target(
        self,
        url: str,
        *,
        substitutions: Mapping[str, TextSubstitutionRule] | None = None,
    ) -> str | None:
        for source_map in (substitutions, self.corrections.slang, self.corrections.typos):
            if not source_map:
                continue
            rule = self._lookup_substitution_rule(url, source_map)
            if rule is not None:
                return rule.target
        return None

    def describe_link(self, hostname: str, path: str) -> str:
        host_candidates = voice_link_host_candidates(hostname)
        for host_candidate in host_candidates:
            for rule in self.link_rules.rules:
                if rule.host != host_candidate:
                    continue
                match = rule.path_pattern.search(path)
                if match is None:
                    continue
                rendered = render_voice_link_template(rule.template, host_candidate, match)
                if rendered:
                    return rendered

        for host_candidate in host_candidates:
            host_label = self.link_rules.host_labels.get(host_candidate)
            if host_label:
                return host_label
        return f"link {spoken_voice_link_host(host_candidates[0])}"

    def _truncate_speech_tokens(self, tokens: list[SpeechToken]) -> tuple[SpeechToken, ...]:
        trimmed: list[SpeechToken] = []
        total_len = 0

        for token in tokens:
            if not token.text:
                continue

            separator_len = 1 if trimmed else 0
            next_len = total_len + separator_len + token.rendered_len()
            if next_len <= self.max_spoken_chars:
                trimmed.append(token)
                total_len = next_len
                continue

            if token.kind is not SpeechTokenKind.TEXT:
                break

            remaining = self.max_spoken_chars - total_len - separator_len
            if remaining <= 0:
                break

            clipped = truncate_voice_text(token.text, remaining).rstrip()
            if clipped:
                trimmed.append(SpeechToken(clipped, token.kind, token.repeat_count))
            break

        return tuple(trimmed)

    @staticmethod
    def _lookup_substitution_rule(
        source: str,
        substitutions: Mapping[str, TextSubstitutionRule],
    ) -> TextSubstitutionRule | None:
        key = resolve_voice_text_rule_key(source, substitutions)
        return substitutions[key] if key is not None else None

    @classmethod
    def _apply_substitution_token(
        cls, token: str, substitutions: Mapping[str, TextSubstitutionRule], *, match_case: bool = False
    ) -> str:
        if not substitutions:
            return token
        for lead, core, tail in cls._token_match_candidates(token):
            rule = cls._lookup_substitution_rule(core, substitutions)
            if rule is not None:
                replacement = rule.target
                if match_case and not rule.case_sensitive:
                    replacement = cls._match_token_case(replacement, core)
                return f"{lead}{replacement}{tail}"
        return token

    @staticmethod
    def _token_match_candidates(token: str) -> Iterable[tuple[str, str, str]]:
        yield "", token, ""
        previous_core = token
        for pattern in SUBSTITUTION_TOKEN_RES:
            match = pattern.fullmatch(token)
            if match is None:
                continue
            lead, core, tail = match.groups()
            if core != previous_core:
                yield lead, core, tail
                previous_core = core

    def _apply_pronunciation_token(
        self,
        token: str,
        voice: str,
        pronunciations: Mapping[str, PronunciationOverride],
    ) -> tuple[str, SpeechTokenKind]:
        for lead, core, tail in self._token_match_candidates(token):
            replacement = pronunciations.get(normalise_voice_text_key(core))
            if replacement is not None:
                kind = SpeechTokenKind.PHONEMES if replacement.format is PronunciationFormat.IPA else SpeechTokenKind.TEXT
                return f"{lead}{self._render_pronunciation_override(voice, replacement)}{tail}", kind
        return token, SpeechTokenKind.TEXT

    def _apply_fuzzy_typo_correction(self, token: str) -> str:
        if not self.corrections.fuzzy_targets:
            return token
        match = SUBSTITUTION_TOKEN_RE.fullmatch(token)
        if not match:
            return token

        lead, core, tail = match.groups()
        candidate = self._best_fuzzy_typo_candidate(core)
        if candidate is None:
            return token
        log.debug(f"TTS fuzzy autocorrect token={core!r} replacement={candidate!r}")
        return f"{lead}{candidate}{tail}"

    def _best_fuzzy_typo_candidate(self, token: str) -> str | None:
        if not self._is_fuzzy_autocorrect_candidate(token):
            return None

        lower = normalise_voice_text_key(token)
        if lower in self.corrections.protected:
            return None

        best_candidate: str | None = None
        best_distance: int | None = None
        ambiguous = False
        max_distance = 1 if len(lower) <= 6 else 2

        for candidate in self.corrections.fuzzy_targets:
            if candidate == lower:
                return None
            if abs(len(candidate) - len(lower)) > max_distance:
                continue

            distance = self._bounded_edit_distance(lower, candidate, max_distance)
            if distance is None:
                continue
            if best_distance is None or distance < best_distance:
                best_candidate = candidate
                best_distance = distance
                ambiguous = False
                continue
            if distance == best_distance:
                ambiguous = True

        if ambiguous or best_candidate is None:
            return None
        return best_candidate

    def _is_fuzzy_autocorrect_candidate(self, token: str) -> bool:
        return (
            len(token) >= self.fuzzy_autocorrect_min_len and token.isascii() and token.isalpha() and token.islower()
        )

    @staticmethod
    def _bounded_edit_distance(source: str, target: str, limit: int) -> int | None:
        if source == target:
            return 0
        if not source or not target:
            distance = max(len(source), len(target))
            return distance if distance <= limit else None
        if abs(len(source) - len(target)) > limit:
            return None

        previous = list(range(len(target) + 1))
        for source_index, source_char in enumerate(source, start=1):
            current = [source_index]
            row_min = current[0]
            for target_index, target_char in enumerate(target, start=1):
                substitution_cost = 0 if source_char == target_char else 1
                current_value = min(
                    previous[target_index] + 1,
                    current[target_index - 1] + 1,
                    previous[target_index - 1] + substitution_cost,
                )
                current.append(current_value)
                row_min = min(row_min, current_value)
            if row_min > limit:
                return None
            previous = current

        distance = previous[-1]
        return distance if distance <= limit else None

    @staticmethod
    def _match_token_case(replacement: str, original: str) -> str:
        if not original:
            return replacement
        if original.isupper():
            return replacement.upper()
        if len(original) > 1 and original[0].isupper() and original[1:].islower():
            return replacement[:1].upper() + replacement[1:]
        return replacement

    def _emoji_tag_to_words(
        self,
        tag: str,
        voice: str,
        pronunciations: Mapping[str, PronunciationOverride] | None = None,
        substitutions: Mapping[str, TextSubstitutionRule] | None = None,
    ) -> str:
        raw_name = normalise_voice_text_key(tag.strip(":").strip())
        for key in self._emoji_tag_substitution_keys(raw_name):
            pronunciation = pronunciations.get(key) if pronunciations else None
            replacement = self._render_pronunciation_override(voice, pronunciation) if pronunciation else None
            if replacement is None:
                substitution = self._lookup_substitution_rule(key, substitutions) if substitutions else None
                replacement = substitution.target if substitution is not None else None
            if replacement is None:
                substitution = self._lookup_substitution_rule(key, self.corrections.slang)
                replacement = substitution.target if substitution is not None else None
            if replacement is None:
                substitution = self._lookup_substitution_rule(key, self.corrections.typos)
                replacement = substitution.target if substitution is not None else None
            if replacement is not None:
                return replacement

        name = raw_name.replace("_", " ").replace("-", " ")
        return name.strip() or "emoji"

    def _render_pronunciation_override(self, voice: str, entry: PronunciationOverride) -> str:
        if entry.format is PronunciationFormat.TEXT:
            return entry.value
        if self.supports_ipa(voice):
            return f"[[{entry.value}]]"
        log.warning(
            f"TTS ignored unsupported IPA pronunciation voice={voice!r} value={entry.value[: self.preview_chars]!r}"
        )
        return entry.value

    @staticmethod
    def _emoji_tag_substitution_keys(raw_name: str) -> tuple[str, ...]:
        keys = [raw_name]
        underscore = raw_name.replace("-", "_")
        hyphen = raw_name.replace("_", "-")
        if underscore not in keys:
            keys.append(underscore)
        if hyphen not in keys:
            keys.append(hyphen)
        return tuple(keys)

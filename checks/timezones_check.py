"""Coverage of named and fixed timezone suggestions."""

import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from timezones import parse_timezone, timezone_selection_options


class TimezoneTests(unittest.TestCase):
    def test_timezone_selection_options_are_deduplicated_and_context_sensitive(self) -> None:
        default_options = timezone_selection_options()
        offset_options = timezone_selection_options("+10")
        location_options = timezone_selection_options("mel")
        default_values = {option.value for option in default_options}
        offset_values = {option.value for option in offset_options}
        location_values = {option.value for option in location_options}

        self.assertIn("UTC", default_values)
        self.assertIn("Australia/Melbourne", default_values)
        self.assertNotIn("UTC+10:00", default_values)
        self.assertNotIn("Pacific/Pago_Pago", default_values)
        self.assertEqual(len(default_values), len(default_options))
        self.assertEqual(offset_values, {"UTC+10:00"})
        self.assertIn("Australia/Melbourne", location_values)

        melbourne_option = next(
            option for option in location_options if option.value == "Australia/Melbourne"
        )
        self.assertIn(
            "Australia/Melbourne",
            {
                option.value
                for option in timezone_selection_options(melbourne_option.timezone_code)
            },
        )

    def test_timezone_search_accepts_partial_iana_paths(self) -> None:
        self.assertIsNone(parse_timezone("australia/"))
        locations = {option.value for option in timezone_selection_options("australia/")}
        self.assertTrue({"Australia/Melbourne", "Australia/Sydney"} <= locations)
        for query in ("New York", "New_York", "America/New_York"):
            self.assertEqual(timezone_selection_options(query)[0].value, "America/New_York")

    def test_exact_offset_search_skips_the_regional_catalogue(self) -> None:
        with patch("timezones._regional_options", side_effect=AssertionError):
            for query, name in (("+10:13", "UTC+10:13"), ("-00", "UTC"), ("Z", "UTC")):
                self.assertEqual([option.value for option in timezone_selection_options(query)], [name])
            self.assertEqual(timezone_selection_options("UTC")[0].value, "UTC")
            self.assertFalse(timezone_selection_options("+14:01"))

    def test_cached_offsets_change_at_the_dst_boundary(self) -> None:
        with patch("timezones.datetime") as clock:
            for hour, minute, expected in ((15, 59, "+10:00"), (16, 0, "+11:00")):
                clock.now.return_value = datetime(2026, 10, 3, hour, minute, tzinfo=UTC)
                self.assertEqual(timezone_selection_options("Australia/Melbourne")[0].offset_text, expected)

from html import unescape
import re
import unittest
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from app import app


def score(user, category, pp, acc, country="US", beatmap="Map", **extra):
    return {
        "user": user,
        "category": category,
        "pp": pp,
        "acc": acc,
        "country": country,
        "map": beatmap,
        "beatmap_id": 123,
        **extra,
    }


class AdvancedSearchTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["lang"] = "en"

    def search(self, scores, query_string=""):
        leaderboards = {
            category: [row for row in scores if row["category"] == category]
            for category in sorted({row["category"] for row in scores})
        }
        with patch("app.load_combined_data", return_value=(leaderboards, {})):
            return self.client.get(f"/search{query_string}")

    def test_combines_category_text_country_and_numeric_filters(self):
        scores = [
            score("Alpha", "HD", 150, 98, beatmap="Moonlight"),
            score("Alpha", "HD", 250, 98, beatmap="Moonlight"),
            score("Alpha", "HD", 200, 98, beatmap="Moonlight"),
            score("Beta", "HD", 200, 98, beatmap="Moonlight", country="CA"),
            score("Alpha", "HR", 200, 98, beatmap="Moonlight"),
            score("Alpha", "HD", 200, 90, beatmap="Sunrise"),
        ]
        response = self.search(
            scores,
            "?category=HD&q=moonlight&country=us&min_pp=180&max_pp=220"
            "&min_acc=95&max_acc=99",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Alpha", response.data)
        self.assertNotIn(b"Beta", response.data)
        self.assertIn(b"Results: 1", response.data)

    def test_date_bounds_are_inclusive_and_exclude_undated_rows(self):
        scores = [
            score("AtStart", "HD", 100, 95, ended_at="2025-01-01T00:00:00Z"),
            score("AtEnd", "HR", 100, 95, date="2025-01-02T23:59:59Z"),
            score("Undated", "HD", 100, 95),
            score("Outside", "HR", 100, 95, ended_at="2025-01-03T00:00:00Z"),
        ]
        response = self.search(scores, "?from=2025-01-01&to=2025-01-02")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"AtStart", response.data)
        self.assertIn(b"AtEnd", response.data)
        self.assertNotIn(b"Undated", response.data)
        self.assertNotIn(b"Outside", response.data)
        self.assertIn(b'name="from"', response.data)

    def test_date_controls_are_hidden_without_timestamps_in_both_languages(self):
        scores = [score("Alpha", "HD", 200, 98)]
        english = self.search(scores)
        self.assertIn(b"Advanced search", english.data)
        self.assertIn(b"Country", english.data)
        self.assertIn(b"Date filters and sorting are hidden", english.data)
        self.assertNotIn(b'name="from"', english.data)
        self.assertNotIn(b'name="to"', english.data)

        with self.client.session_transaction() as session:
            session["lang"] = "da"
        danish = self.search(scores)
        self.assertIn("Avanceret søgning".encode(), danish.data)
        self.assertIn("Land".encode(), danish.data)
        self.assertIn("Dato-filtrering".encode(), danish.data)

        unavailable_date_sort = self.search(scores, "?sort=date")
        self.assertIn("Dato-filtrering".encode(), unavailable_date_sort.data)
        self.assertNotIn(b"Alpha", unavailable_date_sort.data)

    def test_sort_direction_and_pagination_preserve_filters(self):
        scores = [score(f"Player{i:02}", "HD", i, 95) for i in range(51)]
        response = self.search(scores, "?q=player&sort=pp&direction=asc&country=us")
        self.assertEqual(response.status_code, 200)
        self.assertLess(response.data.index(b"Player00"), response.data.index(b"Player01"))
        match = re.search(rb'href="([^"]*page=2[^"]*)"', response.data)
        self.assertIsNotNone(match)
        params = parse_qs(urlparse(unescape(match.group(1).decode())).query)
        self.assertEqual(params["q"], ["player"])
        self.assertEqual(params["sort"], ["pp"])
        self.assertEqual(params["direction"], ["asc"])
        self.assertEqual(params["country"], ["us"])

        descending = self.search(scores, "?q=player&sort=pp&direction=desc")
        self.assertLess(
            descending.data.index(b"Player50"), descending.data.index(b"Player49")
        )

    def test_invalid_bounds_show_validation_and_no_results(self):
        scores = [score("Alpha", "HD", 200, 98)]
        invalid_number = self.search(scores, "?min_pp=not-a-number")
        self.assertIn(b"Enter valid numeric bounds", invalid_number.data)
        self.assertNotIn(b"Alpha", invalid_number.data)

        inverted_numbers = self.search(scores, "?min_pp=300&max_pp=200")
        self.assertIn(b"minimum value cannot be greater", inverted_numbers.data)
        self.assertNotIn(b"Alpha", inverted_numbers.data)

        inverted_dates = self.search(scores, "?from=2025-02-02&to=2025-02-01")
        self.assertIn(b"start date cannot be after", inverted_dates.data)
        self.assertNotIn(b"Alpha", inverted_dates.data)


if __name__ == "__main__":
    unittest.main()

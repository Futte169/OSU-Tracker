import unittest

from scanner import build_score_record, finalize_leaderboards


class ScannerIdentityTests(unittest.TestCase):
    def test_builds_record_with_verified_osu_score_id(self):
        record = build_score_record(
            {
                "id": 7001,
                "user_id": 42,
                "pp": 123.45,
                "beatmap": {"id": 100, "version": "Insane"},
                "beatmapset": {"id": 200, "title": "Map"},
            },
            user_id=42,
            username="Player",
            country_code="US",
        )

        self.assertIsNotNone(record)
        self.assertEqual(record["osu_score_id"], 7001)
        self.assertEqual(record["user_id"], 42)

    def test_rejects_score_for_a_different_player(self):
        record = build_score_record(
            {"id": 7001, "user_id": 99, "pp": 123.45},
            user_id=42,
            username="Player",
            country_code="US",
        )

        self.assertIsNone(record)

    def test_rejects_score_without_osu_score_id(self):
        record = build_score_record(
            {"user_id": 42, "pp": 123.45},
            user_id=42,
            username="Player",
            country_code="US",
        )

        self.assertIsNone(record)

    def test_dominance_stats_group_name_changes_by_user_id(self):
        _, stats = finalize_leaderboards(
            {
                "OVERALL": [
                    {"user_id": 42, "user": "CurrentName", "beatmap_id": 1, "pp": 200},
                    {"user_id": 42, "user": "OldName", "beatmap_id": 2, "pp": 180},
                ]
            },
            ("OVERALL",),
        )

        self.assertEqual(stats["OVERALL"], [["CurrentName", 2]])


if __name__ == "__main__":
    unittest.main()

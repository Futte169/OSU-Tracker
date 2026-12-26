import json
import os
import tempfile
import unittest
from unittest.mock import patch

from seed_supabase import load_records


class SeedIdentityTests(unittest.TestCase):
    def test_prefers_overall_player_metadata_for_all_score_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            overall = {
                "leaderboards": {
                    "HD": [
                        {
                            "user_id": 42,
                            "user": "CurrentName",
                            "beatmap_id": 100,
                            "osu_score_id": 7001,
                            "pp": 200,
                        }
                    ]
                }
            }
            specialist = {
                "leaderboards": {
                    "EZHD": [
                        {
                            "user_id": 42,
                            "user": "OldName",
                            "beatmap_id": 101,
                            "osu_score_id": 7002,
                            "pp": 150,
                        }
                    ]
                }
            }
            for name, payload in (
                ("overall.json", overall),
                ("specialist.json", specialist),
            ):
                with open(os.path.join(directory, name), "w", encoding="utf-8") as file:
                    json.dump(payload, file)

            with (
                patch("seed_supabase.BASE_DIR", directory),
                patch(
                    "seed_supabase.DATA_FILES",
                    (("overall.json", "seed"), ("specialist.json", "seed")),
                ),
            ):
                players, scores = load_records()

        self.assertEqual(players[0]["username"], "CurrentName")
        self.assertEqual({score["username"] for score in scores}, {"CurrentName"})
        self.assertEqual({score["osu_score_id"] for score in scores}, {7001, 7002})

    def test_rejects_one_score_id_mapped_to_conflicting_owners(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = {
                "leaderboards": {
                    "HD": [
                        {
                            "user_id": 42,
                            "user": "PlayerA",
                            "beatmap_id": 100,
                            "osu_score_id": 7001,
                            "pp": 200,
                        },
                        {
                            "user_id": 99,
                            "user": "PlayerB",
                            "beatmap_id": 101,
                            "osu_score_id": 7001,
                            "pp": 150,
                        },
                    ]
                }
            }
            with open(os.path.join(directory, "scores.json"), "w", encoding="utf-8") as file:
                json.dump(payload, file)

            with (
                patch("seed_supabase.BASE_DIR", directory),
                patch("seed_supabase.DATA_FILES", (("scores.json", "seed"),)),
                self.assertRaisesRegex(ValueError, "conflicting identities"),
            ):
                load_records()


if __name__ == "__main__":
    unittest.main()

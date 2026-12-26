import json
import os
import tempfile
import unittest
from unittest.mock import patch

import app


class PlayerNameIdentityTests(unittest.TestCase):
    def test_json_leaderboard_uses_one_name_for_same_osu_user_id(self):
        payload = {
            "leaderboards": {
                "OVERALL": [
                    {
                        "user_id": 14715160,
                        "user": "cryshina",
                        "beatmap_id": 1,
                        "pp": 2005.16,
                    },
                    {
                        "user_id": 14715160,
                        "user": "toro-019",
                        "beatmap_id": 2,
                        "pp": 1974.52,
                    },
                ],
                "DT": [
                    {
                        "user_id": 14715160,
                        "user": "toro-019",
                        "beatmap_id": 3,
                        "pp": 1837.16,
                    }
                ],
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "leaderboard.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump(payload, file)

            with (
                patch("app.DATA_FILES", [path]),
                patch("app.SUPABASE_STORE", None),
                patch.dict(
                    app._DATA_CACHE,
                    {
                        "signature": None,
                        "expires_at": 0.0,
                        "leaderboards": {},
                        "stats": {},
                    },
                ),
            ):
                leaderboards, stats = app.load_combined_data(force_refresh=True)

        self.assertEqual(
            {
                score["user"]
                for scores in leaderboards.values()
                for score in scores
            },
            {"cryshina"},
        )
        self.assertEqual(stats["OVERALL"], [("cryshina", 2)])


if __name__ == "__main__":
    unittest.main()

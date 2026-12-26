import unittest
from unittest.mock import patch

from ingest_worker import ScoreIngestor


class FakeStore:
    def __init__(self):
        self.players = [{"user_id": 42, "username": "KnownPlayer", "country": "US"}]
        self.inserted_players = []
        self.score_batches = []
        self.states = []

    def fetch_players(self, user_ids):
        return [player for player in self.players if player["user_id"] in user_ids]

    def insert_players_if_missing(self, players):
        self.inserted_players.extend(players)

    def ingest_live_scores(self, scores):
        self.score_batches.extend(scores)
        return len(scores)

    def save_ingest_state(self, state):
        self.states.append(state)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, pages):
        self.pages = list(pages)
        self.params = []

    def get(self, url, params, timeout):
        self.params.append(params)
        return FakeResponse(self.pages.pop(0))


class IngestWorkerTests(unittest.TestCase):
    def test_ingests_specialist_scores_and_high_pp_only_for_standard_mode(self):
        store = FakeStore()
        ingestor = ScoreIngestor(store)
        count = ingestor.ingest_scores(
            [
                {
                    "ruleset_id": 0,
                    "id": 7001,
                    "user_id": 42,
                    "beatmap_id": 100,
                    "pp": 210,
                    "accuracy": 0.98,
                    "mods": [{"acronym": "EZ"}, {"acronym": "HD"}],
                },
                {
                    "ruleset_id": 0,
                    "id": 7002,
                    "user_id": 99,
                    "beatmap_id": 101,
                    "pp": 700,
                    "accuracy": 0.99,
                    "mods": [{"acronym": "HD"}],
                },
                {
                    "ruleset_id": 1,
                    "user_id": 100,
                    "beatmap_id": 102,
                    "pp": 900,
                    "accuracy": 1,
                    "mods": [],
                },
            ]
        )

        self.assertEqual(count, 3)
        self.assertEqual(
            {(row["user_id"], row["category"]) for row in store.score_batches},
            {(42, "EZHD"), (99, "HD"), (99, "OVERALL")},
        )
        self.assertEqual(store.score_batches[0]["username"], "KnownPlayer")
        self.assertEqual(store.score_batches[0]["osu_score_id"], 7001)
        self.assertEqual(store.score_batches[0]["acc"], 98)
        self.assertEqual(store.inserted_players[1]["username"], "Player 99")

    def test_skips_score_id_reused_for_a_different_player_or_map(self):
        store = FakeStore()
        ingestor = ScoreIngestor(store)
        count = ingestor.ingest_scores(
            [
                {
                    "ruleset_id": 0,
                    "id": 7001,
                    "user_id": 42,
                    "beatmap_id": 100,
                    "pp": 210,
                    "accuracy": 0.98,
                    "mods": [{"acronym": "EZ"}],
                },
                {
                    "ruleset_id": 0,
                    "id": 7001,
                    "user_id": 99,
                    "beatmap_id": 101,
                    "pp": 700,
                    "accuracy": 0.99,
                    "mods": [{"acronym": "HD"}],
                },
            ]
        )

        self.assertEqual(count, 1)
        self.assertEqual(
            {(row["user_id"], row["osu_score_id"]) for row in store.score_batches},
            {(42, 7001)},
        )

    def test_catch_up_advances_cursor_across_full_pages(self):
        store = FakeStore()
        session = FakeSession(
            [
                {"scores": [{}, {}], "meta": {"newest": 100}},
                {"scores": [{}], "meta": {"newest": 101}},
            ]
        )
        ingestor = ScoreIngestor(store, api_session=session)
        ingestor.cursor = 0

        with patch("ingest_worker.POLL_PAGE_SIZE", 2), patch("ingest_worker.time.sleep"):
            ingestor.catch_up()

        self.assertEqual(ingestor.cursor, 101)
        self.assertEqual([params["after"] for params in session.params], [0, 100])
        self.assertEqual(store.states[-1]["cursor_string"], "101")


if __name__ == "__main__":
    unittest.main()

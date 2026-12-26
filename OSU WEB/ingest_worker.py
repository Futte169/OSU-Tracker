"""Ingest relevant live osu! scores from the public oSC cache."""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any

import requests
import socketio

from scanner import SPECIALIST_CATS, classify_score, get_mod_list
from supabase_store import SupabaseStore

LOGGER = logging.getLogger("osu_ingest")
SOURCE = "osc"
OSC_API_URL = "https://osc.kaysting.dev/api"
OSC_SOCKET_URL = "https://osc.kaysting.dev"
OSC_SOCKET_PATH = "ws"
SCORE_BATCH_SIZE = 500
POLL_INTERVAL_SECONDS = 10
POLL_PAGE_SIZE = 1000
HIGH_PP_THRESHOLD = float(os.environ.get("OSU_HIGH_PP_THRESHOLD", "500"))


class ScoreIngestor:
    def __init__(self, store: SupabaseStore, api_session: requests.Session | None = None):
        self.store = store
        self.api_session = api_session or requests.Session()
        self.cursor = 0
        self.ingested_count = 0
        self.state_metadata: dict[str, Any] = {}

    def initialize_cursor(self) -> None:
        state = self.store.fetch_ingest_state(SOURCE)
        if state and state.get("cursor_string"):
            self.cursor = int(state["cursor_string"])
            self.ingested_count = int(state.get("scores_ingested") or 0)
            self.state_metadata = state.get("metadata") or {}
            LOGGER.info("Resuming oSC cursor at %s", self.cursor)
            return

        response = self.api_session.get(f"{OSC_API_URL}/", timeout=20)
        response.raise_for_status()
        payload = response.json()
        self.cursor = int(payload["newest"])
        self.state_metadata = {"initialized_at_cache_latest": True}
        self._save_state()
        LOGGER.info("Initialized oSC cursor at current cache head: %s", self.cursor)

    def ingest_scores(self, scores: list[dict[str, Any]]) -> int:
        candidates: dict[tuple[int, int, str], dict[str, Any]] = {}
        missing_players: dict[int, dict[str, Any]] = {}
        score_identities: dict[int, tuple[int, int]] = {}

        for score in scores:
            if not isinstance(score, dict) or not _is_standard_score(score):
                continue
            pp_value = score.get("pp")
            user_id = score.get("user_id")
            beatmap_id = score.get("beatmap_id")
            if pp_value is None or user_id is None or beatmap_id is None:
                continue

            try:
                pp = float(pp_value)
                user_id = int(user_id)
                beatmap_id = int(beatmap_id)
            except (TypeError, ValueError):
                LOGGER.warning("Skipping score with invalid pp or identifiers: %r", score)
                continue

            raw_score_id = score.get("id")
            if raw_score_id is None:
                raw_score_id = score.get("score_id")
            osu_score_id = None
            if raw_score_id is not None:
                try:
                    osu_score_id = int(raw_score_id)
                except (TypeError, ValueError):
                    LOGGER.warning("Skipping score with invalid osu! score ID: %r", score)
                    continue
                if osu_score_id <= 0:
                    LOGGER.warning("Skipping score with invalid osu! score ID: %r", score)
                    continue
                identity = (user_id, beatmap_id)
                previous_identity = score_identities.get(osu_score_id)
                if previous_identity is not None and previous_identity != identity:
                    LOGGER.error(
                        "Skipping duplicate osu! score ID %d with conflicting identity: %s vs %s",
                        osu_score_id,
                        previous_identity,
                        identity,
                    )
                    continue
                score_identities[osu_score_id] = identity

            overall_category, specialist_category = classify_score(score)
            categories = set()
            if specialist_category in SPECIALIST_CATS:
                categories.add(specialist_category)
            if pp >= HIGH_PP_THRESHOLD:
                categories.add("OVERALL")
                if overall_category:
                    categories.add(overall_category)
            if not categories:
                continue

            mods = "".join(get_mod_list(score))
            try:
                accuracy = float(score.get("accuracy") or 0)
            except (TypeError, ValueError):
                LOGGER.warning("Skipping score with invalid accuracy: %r", score)
                continue
            timestamp = score.get("ended_at") or score.get("created_at")
            player_id = user_id
            missing_players[player_id] = {
                "user_id": player_id,
                "username": f"Player {player_id}",
                "country": "",
            }

            for category in categories:
                record = {
                    "user_id": user_id,
                    "osu_score_id": osu_score_id,
                    "username": f"Player {user_id}",
                    "country": "",
                    "beatmap_id": beatmap_id,
                    "beatmapset_id": score.get("beatmapset_id"),
                    "map_title": score.get("map_title") or f"Beatmap {beatmap_id}",
                    "category": category,
                    "mods": mods,
                    "pp": pp,
                    "acc": accuracy * 100,
                    "ended_at": timestamp,
                    "source": SOURCE,
                }
                key = (user_id, beatmap_id, category)
                previous = candidates.get(key)
                if previous is None or record["pp"] > previous["pp"]:
                    candidates[key] = record

        if not candidates:
            return 0

        known_players = {
            int(player["user_id"]): player
            for player in self.store.fetch_players(list(missing_players))
        }
        for player_id, candidate in missing_players.items():
            if player_id not in known_players:
                continue
            known = known_players[player_id]
            candidate["username"] = known["username"]
            candidate["country"] = known.get("country") or ""

        for record in candidates.values():
            known = known_players.get(record["user_id"])
            if known:
                record["username"] = known["username"]
                record["country"] = known.get("country") or ""

        self.store.insert_players_if_missing(list(missing_players.values()))
        records = list(candidates.values())
        written = 0
        for offset in range(0, len(records), SCORE_BATCH_SIZE):
            written += self.store.ingest_live_scores(
                records[offset : offset + SCORE_BATCH_SIZE]
            )
        self.ingested_count += written
        self._save_state()
        return written

    def catch_up(self) -> None:
        """Recover events missed while disconnected using the cache's timestamp cursor."""
        while True:
            started_at = time.monotonic()
            response = self.api_session.get(
                f"{OSC_API_URL}/scores",
                params={
                    "mode": "osu",
                    "after": self.cursor,
                    "limit": POLL_PAGE_SIZE,
                },
                timeout=30,
            )
            response.raise_for_status()
            payload = response.json()
            scores = payload.get("scores")
            metadata = payload.get("meta") or {}
            if not isinstance(scores, list):
                raise ValueError("oSC returned an unexpected scores response.")

            previous_cursor = self.cursor
            inserted = self.ingest_scores(scores)
            newest = int(metadata.get("newest") or self.cursor)
            if newest > self.cursor:
                self.cursor = newest
                self._save_state()
            LOGGER.info(
                "oSC catch-up batch: received=%d categorized=%d cursor=%d",
                len(scores),
                inserted,
                self.cursor,
            )

            if len(scores) < POLL_PAGE_SIZE or newest <= previous_cursor:
                return

            time.sleep(max(0, 1.1 - (time.monotonic() - started_at)))

    def _save_state(self) -> None:
        self.store.save_ingest_state(
            {
                "source": SOURCE,
                "cursor_string": str(self.cursor),
                "last_seen_score_id": None,
                "last_run_at": datetime.now(timezone.utc).isoformat(),
                "scores_ingested": self.ingested_count,
                "metadata": self.state_metadata,
            }
        )


def _is_standard_score(score: dict[str, Any]) -> bool:
    ruleset = score.get("ruleset_id", score.get("ruleset"))
    return ruleset in (0, "0", "osu", "standard")


def _new_socket_client(
    score_queue: queue.Queue[list[dict[str, Any]]],
    connected_event: threading.Event,
) -> socketio.Client:
    client = socketio.Client(reconnection=False, logger=False, engineio_logger=False)

    @client.on("connect")
    def on_connect() -> None:
        LOGGER.info("Connected to oSC WebSocket")
        connected_event.set()
        client.emit("subscribe", "scores")

    @client.on("disconnect")
    def on_disconnect() -> None:
        connected_event.clear()
        LOGGER.warning("Disconnected from oSC WebSocket; timestamp catch-up remains enabled")

    @client.on("connect_error")
    def on_connect_error(error: Any) -> None:
        LOGGER.warning("oSC WebSocket connection error: %s", error)

    @client.on("scores")
    def on_scores(scores: Any) -> None:
        if isinstance(scores, dict):
            scores = [scores]
        if not isinstance(scores, list):
            LOGGER.warning("Ignoring malformed oSC scores event")
            return
        try:
            score_queue.put_nowait(scores)
        except queue.Full:
            LOGGER.error("oSC event queue is full; timestamp catch-up will recover dropped events")

    return client


def run_worker() -> None:
    store = SupabaseStore.from_env()
    if store is None:
        raise RuntimeError(
            "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to run the ingest worker."
        )

    score_queue: queue.Queue[list[dict[str, Any]]] = queue.Queue(maxsize=1000)
    connected_event = threading.Event()
    client = _new_socket_client(score_queue, connected_event)
    ingestor = ScoreIngestor(store)

    try:
        client.connect(
            OSC_SOCKET_URL,
            socketio_path=OSC_SOCKET_PATH,
            transports=["websocket"],
            wait=True,
            wait_timeout=10,
        )
    except (socketio.exceptions.ConnectionError, requests.RequestException) as exc:
        LOGGER.warning("Initial oSC WebSocket connection failed; will retry: %s", exc)

    ingestor.initialize_cursor()
    next_catch_up = 0.0
    next_connect_attempt = time.monotonic() + 30

    while True:
        now = time.monotonic()
        if now >= next_catch_up:
            try:
                ingestor.catch_up()
            except requests.RequestException:
                LOGGER.exception("oSC catch-up request failed")
            except (ValueError, KeyError, TypeError):
                LOGGER.exception("Could not process oSC catch-up response")
            next_catch_up = time.monotonic() + POLL_INTERVAL_SECONDS

        if not connected_event.is_set() and time.monotonic() >= next_connect_attempt:
            try:
                client.connect(
                    OSC_SOCKET_URL,
                    socketio_path=OSC_SOCKET_PATH,
                    transports=["websocket"],
                    wait=False,
                )
            except socketio.exceptions.ConnectionError:
                LOGGER.exception("oSC WebSocket reconnect failed")
            next_connect_attempt = time.monotonic() + 30

        try:
            scores = score_queue.get(timeout=0.25)
        except queue.Empty:
            continue
        try:
            count = ingestor.ingest_scores(scores)
            LOGGER.info("oSC WebSocket batch: received=%d categorized=%d", len(scores), count)
        except requests.RequestException:
            LOGGER.exception("Supabase write failed for oSC WebSocket batch")
        except (ValueError, KeyError, TypeError):
            LOGGER.exception("Could not process oSC WebSocket batch")
        finally:
            score_queue.task_done()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_worker()


if __name__ == "__main__":
    main()

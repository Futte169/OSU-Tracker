"""Idempotently import the existing leaderboard JSON files into Supabase."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

from supabase_store import SupabaseStore

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_FILES = (
    ("leaderboard.json", "seed"),
    ("specialist_leaderboard.json", "seed"),
    ("specialist_leaderboard_Local.json", "seed-local"),
)
BATCH_SIZE = 500


def load_records() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    players: dict[int, dict[str, Any]] = {}
    scores: dict[tuple[int, int, str], dict[str, Any]] = {}

    for filename, source in DATA_FILES:
        path = os.path.join(BASE_DIR, filename)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as data_file:
            document = json.load(data_file)
        if not isinstance(document, dict):
            if isinstance(document, list):
                print(
                    f"Skipping {filename}: legacy entries lack user_id and beatmap_id."
                )
                continue
            raise ValueError(f"{filename} must contain a JSON object.")

        leaderboards = document.get("leaderboards", document)
        if not isinstance(leaderboards, dict):
            raise ValueError(f"{filename} has an invalid leaderboards field.")

        for category, entries in leaderboards.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                user_id = entry.get("user_id")
                beatmap_id = entry.get("beatmap_id")
                username = entry.get("user") or entry.get("username")
                if user_id is None or beatmap_id is None or not username:
                    continue

                user_id = int(user_id)
                beatmap_id = int(beatmap_id)
                country = entry.get("country") or ""
                players[user_id] = {
                    "user_id": user_id,
                    "username": username,
                    "country": country,
                }
                score = {
                    "user_id": user_id,
                    "username": username,
                    "country": country,
                    "beatmap_id": beatmap_id,
                    "beatmapset_id": entry.get("beatmapset_id"),
                    "map_title": entry.get("map") or "Unknown",
                    "category": str(category).upper(),
                    "mods": _normalize_mods(entry.get("mods")),
                    "pp": float(entry.get("pp") or 0),
                    "acc": float(entry.get("acc") or 0),
                    "ended_at": entry.get("ended_at") or entry.get("date"),
                    "source": source,
                }
                key = (user_id, beatmap_id, score["category"])
                previous = scores.get(key)
                if previous is None or score["pp"] > previous["pp"]:
                    scores[key] = score

    return list(players.values()), list(scores.values())


def _normalize_mods(value: Any) -> str:
    if isinstance(value, list):
        return "".join(
            item.get("acronym", "") if isinstance(item, dict) else str(item)
            for item in value
        )
    return str(value or "")


def batches(records: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(records), BATCH_SIZE):
        yield records[start : start + BATCH_SIZE]


def main() -> None:
    store = SupabaseStore.from_env()
    if store is None:
        raise SystemExit(
            "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY before running this importer."
        )

    players, scores = load_records()
    for batch in batches(players):
        store.upsert_players(batch)
    for batch in batches(scores):
        store.upsert_scores(batch)

    print(f"Imported {len(players)} players and {len(scores)} unique scores.")


if __name__ == "__main__":
    main()

"""Idempotently import the existing leaderboard JSON files into Supabase."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

from supabase_store import SupabaseStore

try:
    import psycopg
except ImportError:
    psycopg = None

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
    score_identities: dict[tuple[int, str], tuple[int, int]] = {}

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
                # The daily overall scan is loaded first; later specialist snapshots may be older.
                players.setdefault(
                    user_id,
                    {
                        "user_id": user_id,
                        "username": username,
                        "country": country,
                    },
                )
                osu_score_id = entry.get("osu_score_id")
                if osu_score_id is not None:
                    osu_score_id = int(osu_score_id)
                    if osu_score_id <= 0:
                        raise ValueError(
                            f"{filename} contains invalid osu_score_id {osu_score_id}."
                        )
                score = {
                    "user_id": user_id,
                    "username": username,
                    "country": country,
                    "osu_score_id": osu_score_id,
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
                if osu_score_id is not None:
                    score_id_key = (osu_score_id, score["category"])
                    score_identity = (user_id, beatmap_id)
                    prior_identity = score_identities.get(score_id_key)
                    if prior_identity is not None and prior_identity != score_identity:
                        raise ValueError(
                            f"{filename} associates osu_score_id {osu_score_id} "
                            f"and category {score['category']} with conflicting "
                            f"identities {prior_identity} and {score_identity}."
                        )
                    score_identities[score_id_key] = score_identity
                key = (user_id, beatmap_id, score["category"])
                previous = scores.get(key)
                if previous is None or score["pp"] > previous["pp"]:
                    scores[key] = score

    for score in scores.values():
        player = players[score["user_id"]]
        score["username"] = player["username"]
        score["country"] = player["country"]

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


def import_from_postgres(database_url: str) -> None:
    players, scores = load_records()
    _validate_snapshot(players, scores)
    with psycopg.connect(database_url, sslmode="require") as connection:
        with connection.cursor() as cursor:
            for batch in batches(players):
                cursor.executemany(
                    """
                    insert into public.players (user_id, username, country)
                    values (%(user_id)s, %(username)s, %(country)s)
                    on conflict (user_id) do update set
                        username = excluded.username,
                        country = excluded.country,
                        updated_at = now()
                    """,
                    batch,
                )
            cursor.execute(
                "delete from public.scores where source in ('seed', 'seed-local')"
            )
            for batch in batches(scores):
                cursor.executemany(
                    """
                    insert into public.scores (
                        user_id, osu_score_id, username, country, beatmap_id, beatmapset_id,
                        map_title, category, mods, pp, acc, ended_at, source
                    )
                    values (
                        %(user_id)s, %(osu_score_id)s, %(username)s, %(country)s, %(beatmap_id)s,
                        %(beatmapset_id)s, %(map_title)s, %(category)s, %(mods)s,
                        %(pp)s, %(acc)s, %(ended_at)s, %(source)s
                    )
                    on conflict (user_id, beatmap_id, category) do update set
                        osu_score_id = excluded.osu_score_id,
                        username = excluded.username,
                        country = excluded.country,
                        beatmapset_id = excluded.beatmapset_id,
                        map_title = excluded.map_title,
                        mods = excluded.mods,
                        pp = excluded.pp,
                        acc = excluded.acc,
                        ended_at = excluded.ended_at,
                        source = excluded.source,
                        updated_at = now()
                    """,
                    batch,
                )
            cursor.execute(
                """
                insert into public.ingest_state (
                    source, cursor_string, last_run_at, scores_ingested, metadata
                )
                values (
                    'seed-sync', null, now(), %s,
                    jsonb_build_object('players', %s, 'scores', %s)
                )
                on conflict (source) do update set
                    last_run_at = excluded.last_run_at,
                    scores_ingested = excluded.scores_ingested,
                    metadata = excluded.metadata
                """,
                (len(scores), len(players), len(scores)),
            )
    print(f"Imported {len(players)} players and {len(scores)} unique scores.")


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        if psycopg is None:
            raise SystemExit("Install dependencies: pip install -r requirements.txt")
        import_from_postgres(database_url)
        return

    store = SupabaseStore.from_env()
    if store is None:
        raise SystemExit(
            "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY before running this importer."
        )

    players, scores = load_records()
    _validate_snapshot(players, scores)
    affected = store.replace_seed_snapshot(players, scores)
    print(f"Synced {len(players)} players and {affected} scores to Supabase.")


def _validate_snapshot(
    players: list[dict[str, Any]], scores: list[dict[str, Any]]
) -> None:
    if not players or not scores:
        raise ValueError("Refusing to replace the Supabase seed snapshot with empty data.")


if __name__ == "__main__":
    main()

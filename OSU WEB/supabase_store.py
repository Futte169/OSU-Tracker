"""Small PostgREST client for the app's Supabase tables."""

from __future__ import annotations

import os
from typing import Any

import requests

SCORE_COLUMNS = (
    "id,user_id,osu_score_id,username,country,beatmap_id,beatmapset_id,map_title,"
    "category,mods,pp,acc,ended_at,source"
)


class SupabaseStore:
    def __init__(self, url: str, service_role_key: str, timeout: int = 20):
        self.rest_url = f"{url.rstrip('/')}/rest/v1"
        self.headers = {
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
        }
        self.timeout = timeout
        self.session = requests.Session()

    @classmethod
    def from_env(cls) -> SupabaseStore | None:
        url = os.environ.get("SUPABASE_URL")
        key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if not url and not key:
            return None
        if not url or not key:
            raise RuntimeError(
                "Both SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured."
            )
        return cls(url, key)

    def fetch_scores(self, page_size: int = 1000) -> list[dict[str, Any]]:
        """Fetch all rows in stable ID order, paging past PostgREST's row limit."""
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            response = self.session.get(
                f"{self.rest_url}/scores",
                headers=self.headers,
                params={
                    "select": SCORE_COLUMNS,
                    "order": "id.asc",
                    "limit": page_size,
                    "offset": offset,
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError("Supabase returned an unexpected scores response.")
            rows.extend(page)
            if len(page) < page_size:
                return rows
            offset += len(page)

    def upsert_players(self, players: list[dict[str, Any]]) -> None:
        self._upsert("players", "user_id", players)

    def insert_players_if_missing(self, players: list[dict[str, Any]]) -> None:
        if not players:
            return
        response = self.session.post(
            f"{self.rest_url}/players",
            headers={
                **self.headers,
                "Content-Type": "application/json",
                "Prefer": "resolution=ignore-duplicates,return=minimal",
            },
            params={"on_conflict": "user_id"},
            json=players,
            timeout=self.timeout,
        )
        response.raise_for_status()

    def fetch_players(self, user_ids: list[int]) -> list[dict[str, Any]]:
        if not user_ids:
            return []
        players: list[dict[str, Any]] = []
        for offset in range(0, len(user_ids), 200):
            batch = user_ids[offset : offset + 200]
            response = self.session.get(
                f"{self.rest_url}/players",
                headers=self.headers,
                params={
                    "select": "user_id,username,country",
                    "user_id": f"in.({','.join(str(user_id) for user_id in batch)})",
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError("Supabase returned an unexpected players response.")
            players.extend(page)
        return players

    def upsert_scores(self, scores: list[dict[str, Any]]) -> None:
        self._upsert("scores", "user_id,beatmap_id,category", scores)

    def replace_seed_snapshot(
        self, players: list[dict[str, Any]], scores: list[dict[str, Any]]
    ) -> int:
        response = self.session.post(
            f"{self.rest_url}/rpc/replace_seed_snapshot",
            headers={
                **self.headers,
                "Content-Type": "application/json",
            },
            json={"player_rows": players, "score_rows": scores},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return int(response.json())

    def ingest_live_scores(self, scores: list[dict[str, Any]]) -> int:
        if not scores:
            return 0
        response = self.session.post(
            f"{self.rest_url}/rpc/ingest_live_scores",
            headers={
                **self.headers,
                "Content-Type": "application/json",
            },
            json={"score_batch": scores},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return int(response.json())

    def fetch_ingest_state(self, source: str) -> dict[str, Any] | None:
        response = self.session.get(
            f"{self.rest_url}/ingest_state",
            headers=self.headers,
            params={
                "select": "source,cursor_string,last_seen_score_id,scores_ingested,metadata",
                "source": f"eq.{source}",
                "limit": 1,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise ValueError("Supabase returned an unexpected ingest_state response.")
        return rows[0] if rows else None

    def save_ingest_state(self, state: dict[str, Any]) -> None:
        self._upsert("ingest_state", "source", [state])

    def _upsert(
        self, table: str, conflict_columns: str, records: list[dict[str, Any]]
    ) -> None:
        if not records:
            return
        response = self.session.post(
            f"{self.rest_url}/{table}",
            headers={
                **self.headers,
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
            params={"on_conflict": conflict_columns},
            json=records,
            timeout=self.timeout,
        )
        response.raise_for_status()

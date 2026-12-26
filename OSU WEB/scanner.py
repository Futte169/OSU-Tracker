"""Unified, resilient osu! API v2 leaderboard scanner.

Replaces the duplicated logic in forbedret_scanner.py and Special_scanner.py.
One pass over the rankings populates both leaderboard.json (overall/standard mods)
and specialist_leaderboard.json (EZ/FL specialist mods), halving API usage.

Usage:
    export OSU_CLIENT_ID="your_client_id"
    export OSU_CLIENT_SECRET="your_client_secret"
    python scanner.py --profile both --max-pages 20
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from typing import Any

import requests

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
OAUTH_URL = "https://osu.ppy.sh/oauth/token"
API_BASE = "https://osu.ppy.sh/api/v2"

# Non-PP / cosmetic mods that shouldn't disqualify a score from its mod category.
# (NF and SO affect PP, so they are intentionally NOT stripped.)
IGNORED_MODS = {"SD", "PF", "CL"}

OVERALL_CATS = (
    "OVERALL",
    "NM",
    "HD",
    "HR",
    "DT",
    "HDHR",
    "HDDT",
    "HRDT",
    "HDDTHR",
    "HDDTHRFL",
    "EZ",
    "FL",
)
SPECIALIST_CATS = (
    "EZ",
    "FL",
    "EZFL",
    "EZDT",
    "EZHD",
    "FLDT",
    "EZHDDT",
    "EZFLDT",
)

OVERALL_CATEGORY_MAP = {
    frozenset(): "NM",
    frozenset({"HR"}): "HR",
    frozenset({"HD"}): "HD",
    frozenset({"DT"}): "DT",
    frozenset({"EZ"}): "EZ",
    frozenset({"FL"}): "FL",
    frozenset({"HD", "HR"}): "HDHR",
    frozenset({"HD", "DT"}): "HDDT",
    frozenset({"HR", "DT"}): "HRDT",
    frozenset({"HD", "DT", "HR"}): "HDDTHR",
    frozenset({"HD", "DT", "HR", "FL"}): "HDDTHRFL",
}

SPECIALIST_CATEGORY_MAP = {
    frozenset({"EZ"}): "EZ",
    frozenset({"FL"}): "FL",
    frozenset({"EZ", "FL"}): "EZFL",
    frozenset({"EZ", "DT"}): "EZDT",
    frozenset({"EZ", "HD"}): "EZHD",
    frozenset({"FL", "DT"}): "FLDT",
    frozenset({"EZ", "HD", "DT"}): "EZHDDT",
    frozenset({"EZ", "FL", "DT"}): "EZFLDT",
}

PROFILE_CONFIGS = {
    "overall": {
        "data_file": os.path.join(BASE_DIR, "leaderboard.json"),
        "progress_file": os.path.join(BASE_DIR, "leaderboard_progress.json"),
        "categories": OVERALL_CATS,
        "default_max_pages": 20,  # top 1,000 players
    },
    "specialist": {
        "data_file": os.path.join(BASE_DIR, "specialist_leaderboard.json"),
        "progress_file": os.path.join(BASE_DIR, "specialist_progress.json"),
        "categories": SPECIALIST_CATS,
        "default_max_pages": 200,  # osu! API v2 performance ranking cap (~10,000 players)
    },
}


# ==============================
# PURE HELPERS (unit-testable)
# ==============================
def get_mod_list(score: dict[str, Any]) -> list[str]:
    """Extract mod acronyms from an osu! API v2 score payload."""
    mods = []
    for mod in score.get("mods", []) or []:
        acronym = mod["acronym"] if isinstance(mod, dict) else str(mod)
        if acronym:
            mods.append(acronym.upper())
    return mods


def normalize_mods(mod_list: list[str]) -> frozenset[str]:
    """Normalize mod list for category matching: strip cosmetic mods and map NC -> DT."""
    mods = {m.upper() for m in mod_list if m} - IGNORED_MODS
    if "NC" in mods:
        mods.remove("NC")
        mods.add("DT")
    return frozenset(mods)


def classify_score(score: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return (overall_category, specialist_category) for a score."""
    norm = normalize_mods(get_mod_list(score))
    return OVERALL_CATEGORY_MAP.get(norm), SPECIALIST_CATEGORY_MAP.get(norm)


def build_score_record(
    score: dict[str, Any],
    user_id: int,
    username: str,
    country_code: str,
) -> dict[str, Any] | None:
    """Convert an API score payload to the compact leaderboard JSON schema."""
    pp_value = score.get("pp")
    if pp_value is None:
        return None

    score_user_id = score.get("user_id")
    if score_user_id is None:
        score_user = score.get("user")
        if isinstance(score_user, dict):
            score_user_id = score_user.get("id")
    try:
        score_user_id = int(score_user_id)
        osu_score_id = int(score.get("id"))
    except (TypeError, ValueError):
        print(f"Skipping score with missing or invalid osu! IDs: {score!r}")
        return None
    if score_user_id != user_id:
        print(
            f"Skipping score {osu_score_id}: score owner {score_user_id} "
            f"does not match requested player {user_id}."
        )
        return None
    if osu_score_id <= 0:
        print(f"Skipping score with invalid osu! score ID: {osu_score_id}")
        return None

    original_mods = get_mod_list(score)
    beatmap = score.get("beatmap") or {}
    beatmapset = score.get("beatmapset") or {}
    ended_at = score.get("ended_at") or score.get("created_at")

    record: dict[str, Any] = {
        "pp": round(float(pp_value), 2),
        "user": username,
        "user_id": user_id,
        "osu_score_id": osu_score_id,
        "country": country_code,
        "map": f"{beatmapset.get('title', 'Unknown')} [{beatmap.get('version', '?')}]",
        "beatmap_id": beatmap.get("id"),
        "beatmapset_id": beatmapset.get("id"),
        "mods": "".join(original_mods),
        "acc": round(float(score.get("accuracy", 0)) * 100, 2),
    }
    if ended_at:
        record["ended_at"] = ended_at
    return record


def finalize_leaderboards(
    leaderboards: dict[str, list[dict[str, Any]]],
    categories: tuple[str, ...],
    top_n: int = 100,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[list[Any]]]]:
    """Deduplicate by (user_id, beatmap_id), keep top_n by PP, and compute top-3 stats."""
    cleaned: dict[str, list[dict[str, Any]]] = {}
    stats: dict[str, list[list[Any]]] = {}

    for cat in categories:
        entries = leaderboards.get(cat, [])
        entries_sorted = sorted(entries, key=lambda x: float(x.get("pp") or 0), reverse=True)
        unique: dict[str, dict[str, Any]] = {}
        for sc in entries_sorted:
            user_key = sc.get("user_id")
            if user_key is None:
                user_key = (sc.get("user") or "").lower()
            key = f"{user_key}_{sc.get('beatmap_id')}"
            if key not in unique:
                unique[key] = sc

        final_list = sorted(
            unique.values(), key=lambda x: float(x.get("pp") or 0), reverse=True
        )[:top_n]
        cleaned[cat] = final_list

        counts: dict[Any, tuple[str, int]] = {}
        for sc in final_list:
            name = sc["user"]
            identity = sc.get("user_id")
            if identity is None:
                identity = name.casefold()
            current = counts.get(identity)
            counts[identity] = (
                (name, 1) if current is None else (current[0], current[1] + 1)
            )
        stats[cat] = [
            [name, count]
            for name, count in sorted(
                counts.values(), key=lambda item: item[1], reverse=True
            )[:3]
        ]

    return cleaned, stats


# ==============================
# ATOMIC I/O
# ==============================
def atomic_write_json(path: str, payload: Any) -> None:
    """Write JSON atomically via temp file + os.replace to prevent corruption."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def load_leaderboard_file(path: str, categories: tuple[str, ...]) -> dict[str, list[dict[str, Any]]]:
    empty = {cat: [] for cat in categories}
    if not os.path.exists(path):
        return empty
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"ADVARSEL: Kunne ikke læse {path} ({exc}). Starter med tom data.")
        return empty

    if not isinstance(raw, dict):
        print(
            f"ADVARSEL: {path} har uventet format ({type(raw).__name__}, f.eks. gammel Pipedream-fil). "
            "Starter med tom dict-struktur."
        )
        return empty

    lb = raw.get("leaderboards", raw)
    if not isinstance(lb, dict):
        return empty

    return {cat: list(lb.get(cat, [])) for cat in categories}


def load_progress_file(path: str, default_page: int = 1) -> int:
    if not os.path.exists(path):
        return default_page
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("next_page"), int):
            return max(1, data["next_page"])
    except (json.JSONDecodeError, OSError) as exc:
        print(f"ADVARSEL: Kunne ikke læse progress-fil {path} ({exc}). Starter fra side {default_page}.")
    return default_page


# ==============================
# OSU! API CLIENT
# ==============================
class OsuClient:
    def __init__(self, client_id: str, client_secret: str, timeout: int = 20):
        self.client_id = client_id
        self.client_secret = client_secret
        self.timeout = timeout
        self.session = requests.Session()
        self.token: str | None = None
        self.token_expires_at: float = 0.0

    def authenticate(self) -> None:
        resp = self.session.post(
            OAUTH_URL,
            json={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
                "scope": "public",
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        self.token = payload["access_token"]
        expires_in = int(payload.get("expires_in", 86400))
        # Refresh 60s early
        self.token_expires_at = time.time() + max(60, expires_in - 60)

    def _ensure_token(self) -> None:
        if not self.token or time.time() >= self.token_expires_at:
            self.authenticate()

    def get(self, url: str, params: dict[str, Any] | None = None, max_retries: int = 5) -> requests.Response | None:
        self._ensure_token()
        for attempt in range(max_retries):
            headers = {"Authorization": f"Bearer {self.token}"}
            try:
                resp = self.session.get(url, headers=headers, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                wait = min(30, 2**attempt)
                print(f"Netværksfejl ({exc}). Prøver igen om {wait}s...")
                time.sleep(wait)
                continue

            if resp.status_code == 200:
                return resp
            if resp.status_code == 401:
                print("Token udløbet — fornyer OAuth token...")
                self.authenticate()
                continue
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                try:
                    wait = max(1.0, float(retry_after)) if retry_after else min(60.0, 5.0 * (attempt + 1))
                except ValueError:
                    wait = min(60.0, 5.0 * (attempt + 1))
                print(f"Rate limited (429). Venter {wait:.1f}s (forsøg {attempt + 1}/{max_retries})...")
                time.sleep(wait)
                continue
            if resp.status_code >= 500:
                wait = min(30, 2**attempt)
                print(f"Serverfejl ({resp.status_code}). Prøver igen om {wait}s...")
                time.sleep(wait)
                continue

            print(f"HTTP {resp.status_code} for {url}: {resp.text[:200]}")
            return None

        print(f"Gav op efter {max_retries} forsøg for {url}")
        return None


# ==============================
# RUNNER
# ==============================
def run_scan(
    profile: str = "both",
    mode: str = "osu",
    start_page: int | None = None,
    max_pages: int | None = None,
    pages_per_run: int | None = None,
    wrap: bool = False,
    sleep_time: float = 0.1,
    reset: bool = False,
) -> None:
    client_id = os.environ.get("OSU_CLIENT_ID") or os.environ.get("CLIENT_ID")
    client_secret = os.environ.get("OSU_CLIENT_SECRET") or os.environ.get("CLIENT_SECRET")
    if not client_id or not client_secret:
        raise SystemExit(
            "Manglende OSU_CLIENT_ID eller OSU_CLIENT_SECRET.\n"
            "Sæt dem i dit miljø (f.eks. `export OSU_CLIENT_ID=...` og `export OSU_CLIENT_SECRET=...`)."
        )

    active_profiles = ["overall", "specialist"] if profile == "both" else [profile]
    leaderboards: dict[str, dict[str, list[dict[str, Any]]]] = {}
    progress_pages: dict[str, int] = {}

    for prof in active_profiles:
        cfg = PROFILE_CONFIGS[prof]
        if reset:
            leaderboards[prof] = {cat: [] for cat in cfg["categories"]}
            progress_pages[prof] = 1
        else:
            leaderboards[prof] = load_leaderboard_file(cfg["data_file"], cfg["categories"])
            progress_pages[prof] = load_progress_file(cfg["progress_file"], default_page=1)

    if start_page is None:
        start_page = min(progress_pages.values())
    if max_pages is None:
        max_pages = max(PROFILE_CONFIGS[p]["default_max_pages"] for p in active_profiles)
    if wrap and start_page > max_pages:
        start_page = 1

    end_page = max_pages
    if pages_per_run is not None and pages_per_run > 0:
        end_page = min(max_pages, start_page + pages_per_run - 1)

    client = OsuClient(client_id, client_secret)
    client.authenticate()
    score_owners: dict[int, tuple[int, int | None]] = {}

    print(
        f"--- Scanner startet | profil={profile} | mode={mode} | sider {start_page}..{end_page} (max={max_pages}) ---"
    )

    for page in range(start_page, end_page + 1):
        print(f"\n[Side {page}/{end_page}] Henter spillere...")
        rank_resp = client.get(f"{API_BASE}/rankings/{mode}/performance", params={"page": page})
        if rank_resp is None:
            print(f"Kunne ikke hente ranking side {page}. Stopper pænt.")
            break

        players = rank_resp.json().get("ranking", [])
        if not players:
            print(f"Side {page} er tom — ingen flere spillere i API'et. Færdig!")
            break

        for idx, entry in enumerate(players, start=1):
            user = entry.get("user") or {}
            user_id = user.get("id")
            username = user.get("username")
            country_code = user.get("country_code", "")
            if not user_id or not username:
                continue

            if idx == 1 or idx % 10 == 0:
                print(f"  [{idx}/{len(players)}] {username}")

            best_resp = client.get(
                f"{API_BASE}/users/{user_id}/scores/best",
                params={"mode": mode, "limit": 100},
            )
            if best_resp is not None:
                scores = best_resp.json()
                for sc in scores:
                    record = build_score_record(sc, user_id, username, country_code)
                    if record is None:
                        continue
                    score_id = record["osu_score_id"]
                    score_map = record["beatmap_id"]
                    prior_owner = score_owners.get(score_id)
                    identity = (user_id, score_map)
                    if prior_owner is not None and prior_owner != identity:
                        print(
                            f"Skipping duplicate osu! score ID {score_id}: "
                            f"already associated with {prior_owner}, got {identity}."
                        )
                        continue
                    score_owners[score_id] = identity
                    overall_cat, spec_cat = classify_score(sc)

                    if "overall" in leaderboards and page <= PROFILE_CONFIGS["overall"]["default_max_pages"]:
                        leaderboards["overall"]["OVERALL"].append(record)
                        if overall_cat and overall_cat in leaderboards["overall"]:
                            leaderboards["overall"][overall_cat].append(record)

                    if "specialist" in leaderboards and spec_cat and spec_cat in leaderboards["specialist"]:
                        leaderboards["specialist"][spec_cat].append(record)

            if sleep_time > 0:
                time.sleep(sleep_time)

        # Save after every page atomically
        for prof in active_profiles:
            cfg = PROFILE_CONFIGS[prof]
            if prof == "overall" and page > cfg["default_max_pages"] and max_pages > cfg["default_max_pages"]:
                continue
            cleaned, stats = finalize_leaderboards(leaderboards[prof], cfg["categories"])
            leaderboards[prof] = cleaned
            atomic_write_json(cfg["data_file"], {"leaderboards": cleaned, "stats": stats})
            next_page = 1 if (wrap and page >= max_pages) else (page + 1)
            atomic_write_json(cfg["progress_file"], {"next_page": next_page})

        print(f"Side {page} færdig og gemt.")

    print("\nScanner færdig!")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Unified osu! API v2 specialist leaderboard scanner")
    parser.add_argument(
        "--profile",
        choices=("overall", "specialist", "both"),
        default="both",
        help="Which leaderboard(s) to populate (default: both in a single pass)",
    )
    parser.add_argument("--mode", default="osu", help="osu! game mode (default: osu)")
    parser.add_argument("--start-page", type=int, default=None, help="Override saved progress page")
    parser.add_argument("--max-pages", type=int, default=None, help="Last ranking page to scan (50 players/page)")
    parser.add_argument("--pages-per-run", type=int, default=None, help="Scan at most N pages in this run")
    parser.add_argument("--wrap", action="store_true", help="Wrap back to page 1 after reaching max-pages")
    parser.add_argument("--sleep", type=float, default=0.1, help="Delay in seconds between player requests")
    parser.add_argument("--reset", action="store_true", help="Ignore existing JSON and progress files")
    args = parser.parse_args(argv)

    run_scan(
        profile=args.profile,
        mode=args.mode,
        start_page=args.start_page,
        max_pages=args.max_pages,
        pages_per_run=args.pages_per_run,
        wrap=args.wrap,
        sleep_time=args.sleep,
        reset=args.reset,
    )


if __name__ == "__main__":
    main()

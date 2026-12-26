from datetime import date, datetime, timezone
from urllib.parse import urlparse
import json
import math
import os
import secrets
import time

from flask import Flask, redirect, render_template, request, session, url_for
from supabase_store import SupabaseStore

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

# Dynamisk sti så den virker både lokalt og på Render
basedir = os.path.abspath(os.path.dirname(__file__))
ALLOWED_LANGS = {"da", "en"}
DATA_FILES = [
    "leaderboard.json",
    "specialist_leaderboard.json",
    "specialist_leaderboard_Local.json",
]
MOD_ICON_ALIASES = {
    "cl": "mod-classic.png",
    "v2": "mod-score-v2.png",
    "sv2": "mod-score-v2.png",
}

_DATA_CACHE = {
    "signature": None,
    "expires_at": 0.0,
    "leaderboards": {},
    "stats": {},
}
_WARNED_FILES = set()
SUPABASE_STORE = SupabaseStore.from_env()


# --- OVERSÆTTELSES LOGIK ---
def load_translations():
    path = os.path.join(basedir, "translations.json")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"FEJL: Kunne ikke læse translations.json: {e}")
    return {
        "da": {"our_process": "Vores Proces"},
        "en": {"our_process": "Our Process"},
    }


translations = load_translations()


def _discover_mod_icons():
    mods_dir = os.path.join(basedir, "static", "mods")
    icons = {}
    if os.path.isdir(mods_dir):
        for name in os.listdir(mods_dir):
            if name.lower().endswith(".png") and "(" not in name:
                stem = os.path.splitext(name)[0].lower()
                icons[stem] = name
    return icons


MOD_ICONS = _discover_mod_icons()


def get_mod_tokens(mods_value):
    """Split a mod string (e.g. 'HDHRSDNC') into display items with optional PNG icon filenames."""
    if not mods_value:
        return [{"code": "NM", "icon": MOD_ICONS.get("nomod")}]

    if isinstance(mods_value, list):
        raw_codes = [
            (m.get("acronym") if isinstance(m, dict) else str(m)).upper()
            for m in mods_value
            if m
        ]
    else:
        s = str(mods_value).strip().upper()
        if not s or s in ("OVERALL", "NM"):
            return [{"code": "NM", "icon": MOD_ICONS.get("nomod")}]
        raw_codes = [s[i : i + 2] for i in range(0, len(s), 2)]

    tokens = []
    for code in raw_codes:
        key = code.lower()
        icon = MOD_ICONS.get(key)
        if not icon and key in MOD_ICON_ALIASES:
            alias_file = MOD_ICON_ALIASES[key]
            if os.path.exists(os.path.join(basedir, "static", "mods", alias_file)):
                icon = alias_file
        tokens.append({"code": code, "icon": icon})
    return tokens


@app.context_processor
def inject_helpers():
    """Expose t(key), current lang, and mod icon helper in all templates."""
    lang = session.get("lang", "da")
    if lang not in ALLOWED_LANGS:
        lang = "da"

    def t(key):
        return translations.get(lang, translations.get("da", {})).get(key, key)

    return dict(t=t, lang=lang, get_mod_tokens=get_mod_tokens)


def _is_safe_referrer(referrer):
    if not referrer:
        return False
    parsed = urlparse(referrer)
    if not parsed.netloc:
        return referrer.startswith("/") and not referrer.startswith("//")
    return parsed.netloc == request.host and parsed.scheme in ("http", "https")


@app.route("/set_lang/<lang>")
def set_lang(lang):
    """Switch language safely and redirect back to the current page."""
    if lang in ALLOWED_LANGS:
        session["lang"] = lang
    target = request.referrer if _is_safe_referrer(request.referrer) else url_for("home")
    return redirect(target)


# --- DATA LOGIK ---
def _score_identity(score):
    user_key = score.get("user_id")
    if user_key is None:
        user_key = (score.get("user") or score.get("username") or "").lower()
    return f"{user_key}_{score.get('beatmap_id')}"


def _parse_timestamp(value):
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _score_timestamp(score):
    timestamp = _parse_timestamp(score.get("ended_at"))
    return (
        timestamp
        if timestamp is not None
        else _parse_timestamp(score.get("date"))
    )


def _parse_search_number(value, minimum, maximum):
    if not value:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("invalid")
    if not math.isfinite(number) or number < minimum or (
        maximum is not None and number > maximum
    ):
        raise ValueError("invalid")
    return number


def _compute_cache_signature():
    sig = []
    for filename in DATA_FILES:
        path = os.path.join(basedir, filename)
        if os.path.exists(path):
            stat = os.stat(path)
            sig.append((filename, stat.st_mtime_ns, stat.st_size))
        else:
            sig.append((filename, None, None))
    return tuple(sig)


def load_combined_data(force_refresh=False):
    """Load, merge, deduplicate, sort, and compute dominance stats (cached by file mtime)."""
    signature = ("supabase",) if SUPABASE_STORE else _compute_cache_signature()
    if (
        not force_refresh
        and _DATA_CACHE["signature"] == signature
        and (not SUPABASE_STORE or time.monotonic() < _DATA_CACHE["expires_at"])
    ):
        return _DATA_CACHE["leaderboards"], _DATA_CACHE["stats"]

    combined_leaderboards = {}
    canonical_names = {}

    if SUPABASE_STORE:
        for row in SUPABASE_STORE.fetch_scores():
            score = {
                "user": row["username"],
                "user_id": row["user_id"],
                "country": row.get("country") or "",
                "beatmap_id": row["beatmap_id"],
                "beatmapset_id": row.get("beatmapset_id"),
                "map": row["map_title"],
                "mods": row.get("mods") or "",
                "pp": float(row.get("pp") or 0),
                "acc": float(row.get("acc") or 0),
                "ended_at": row.get("ended_at"),
            }
            combined_leaderboards.setdefault(row["category"].upper(), {})[
                _score_identity(score)
            ] = score
    else:
        for filename in DATA_FILES:
            path = os.path.join(basedir, filename)
            if not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                if not isinstance(data, dict):
                    if filename not in _WARNED_FILES:
                        print(
                            f"ADVARSEL: Springer over {filename} (forventede dict, fik {type(data).__name__})."
                        )
                        _WARNED_FILES.add(filename)
                    continue
                current_lboards = data.get("leaderboards", data)
                if not isinstance(current_lboards, dict):
                    continue

                for cat, scores in current_lboards.items():
                    if not isinstance(scores, list):
                        continue
                    cat_key = cat.upper()
                    bucket = combined_leaderboards.setdefault(cat_key, {})
                    for raw in scores:
                        if not isinstance(raw, dict):
                            continue
                        user = raw.get("user") or raw.get("username")
                        if not user or raw.get("beatmap_id") is None:
                            continue
                        score = raw.copy()
                        score.setdefault("user", user)
                        score["pp"] = float(score.get("pp") or 0)
                        score["acc"] = float(score.get("acc") or 0)
                        user_id = score.get("user_id")
                        if user_id is not None:
                            try:
                                user_id = int(user_id)
                            except (TypeError, ValueError):
                                user_id = None
                            if user_id is not None:
                                score["user_id"] = user_id
                                priority = 0 if cat_key == "OVERALL" else 1
                                candidate = (priority, score["pp"], user)
                                current = canonical_names.get(user_id)
                                if (
                                    current is None
                                    or priority < current[0]
                                    or (priority == current[0] and candidate[1] > current[1])
                                ):
                                    canonical_names[user_id] = candidate
                        key = _score_identity(score)
                        existing = bucket.get(key)
                        if existing is None or score["pp"] > existing["pp"]:
                            bucket[key] = score
            except Exception as e:
                print(f"FEJL: Kunne ikke læse {filename}: {e}")

        for bucket in combined_leaderboards.values():
            for score in bucket.values():
                user_id = score.get("user_id")
                if user_id in canonical_names:
                    score["user"] = canonical_names[user_id][2]

    final_leaderboards = {}
    final_stats = {}

    for cat, bucket in combined_leaderboards.items():
        ranked = sorted(bucket.values(), key=lambda x: x["pp"], reverse=True)
        for idx, score in enumerate(ranked, start=1):
            score["rank"] = idx
        final_leaderboards[cat] = ranked

        # Recompute top-3 dominance from merged top 100
        player_counts = {}
        for sc in ranked[:100]:
            name = sc["user"]
            player_key = sc.get("user_id")
            if player_key is None:
                player_key = name.casefold()
            current = player_counts.get(player_key)
            if current is None:
                player_counts[player_key] = [name, 1]
            else:
                current[1] += 1
        final_stats[cat] = sorted(
            ((name, count) for name, count in player_counts.values()),
            key=lambda item: item[1],
            reverse=True,
        )[:3]

    _DATA_CACHE["signature"] = signature
    _DATA_CACHE["expires_at"] = time.monotonic() + 30
    _DATA_CACHE["leaderboards"] = final_leaderboards
    _DATA_CACHE["stats"] = final_stats
    return final_leaderboards, final_stats


def _collect_all_players(all_leaderboards):
    players = set()
    for scores in all_leaderboards.values():
        for s in scores:
            if s.get("user"):
                players.add(s["user"])
    return sorted(players, key=str.lower)


# --- FORSIDE ---
@app.route("/")
def home():
    all_leaderboards, _ = load_combined_data(
        force_refresh=request.args.get("refresh") == "1"
    )
    all_players = set()
    unique_scores = {}
    activity_pool = {}

    for mod_cat, scores in all_leaderboards.items():
        for s in scores:
            user = s.get("user")
            b_id = s.get("beatmap_id")
            if user and b_id is not None:
                all_players.add(user)
                score_key = _score_identity(s)
                existing = unique_scores.get(score_key)
                if existing is None or s["pp"] > existing["pp"]:
                    s_meta = s.copy()
                    s_meta["category"] = mod_cat
                    unique_scores[score_key] = s_meta

                ts = _parse_timestamp(s.get("ended_at") or s.get("date"))
                if ts is not None:
                    prev = activity_pool.get(score_key)
                    if prev is None or ts > prev[0]:
                        r_meta = s.copy()
                        r_meta["category"] = mod_cat
                        activity_pool[score_key] = (ts, r_meta)

    sorted_unique_scores = sorted(
        unique_scores.values(), key=lambda x: x.get("pp", 0), reverse=True
    )
    overall_top_scores = sorted_unique_scores[:10]

    if activity_pool:
        recent_activity = [
            item[1]
            for item in sorted(activity_pool.values(), key=lambda x: x[0], reverse=True)[:8]
        ]
        activity_is_dated = True
    else:
        # Fallback when datasets don't carry score timestamps yet
        recent_activity = sorted_unique_scores[:8]
        activity_is_dated = False

    return render_template(
        "home.html",
        player_count=len(all_players),
        score_count=len(unique_scores),
        top_scores=overall_top_scores,
        recent_scores=recent_activity,
        activity_is_dated=activity_is_dated,
        all_players=sorted(all_players, key=str.lower),
        supabase_url=os.environ.get("SUPABASE_URL"),
        supabase_anon_key=os.environ.get("SUPABASE_ANON_KEY"),
    )


@app.route("/search", endpoint="advanced_search")
def advanced_search():
    all_leaderboards, _ = load_combined_data()
    categories = sorted(all_leaderboards)
    has_dated_scores = any(
        _score_timestamp(score) is not None
        for scores in all_leaderboards.values()
        for score in scores
    )
    countries = sorted(
        {
            str(score.get("country")).upper()
            for scores in all_leaderboards.values()
            for score in scores
            if score.get("country")
        }
    )
    filters = {
        key: request.args.get(key, "").strip()
        for key in (
            "category",
            "q",
            "country",
            "min_pp",
            "max_pp",
            "min_acc",
            "max_acc",
            "from",
            "to",
            "sort",
            "direction",
        )
    }
    filters["category"] = filters["category"] or "all"
    filters["sort"] = filters["sort"] or "pp"
    filters["direction"] = filters["direction"] or "desc"
    errors = []

    if filters["category"] != "all" and filters["category"] not in categories:
        errors.append("search_invalid_category")
    if filters["sort"] not in {"pp", "acc", "date"}:
        errors.append("search_invalid_sort")
    if filters["direction"] not in {"asc", "desc"}:
        errors.append("search_invalid_direction")

    bounds = {}
    for key, minimum, maximum in (
        ("min_pp", 0, None),
        ("max_pp", 0, None),
        ("min_acc", 0, 100),
        ("max_acc", 0, 100),
    ):
        try:
            bounds[key] = _parse_search_number(filters[key], minimum, maximum)
        except ValueError:
            bounds[key] = None
            if "search_invalid_number" not in errors:
                errors.append("search_invalid_number")
    if (
        bounds["min_pp"] is not None
        and bounds["max_pp"] is not None
        and bounds["min_pp"] > bounds["max_pp"]
    ) or (
        bounds["min_acc"] is not None
        and bounds["max_acc"] is not None
        and bounds["min_acc"] > bounds["max_acc"]
    ):
        errors.append("search_inverted_number_bounds")

    date_bounds = {}
    for key in ("from", "to"):
        try:
            date_bounds[key] = (
                date.fromisoformat(filters[key]) if filters[key] else None
            )
        except ValueError:
            date_bounds[key] = None
            errors.append("search_invalid_date")
    if (
        date_bounds["from"] is not None
        and date_bounds["to"] is not None
        and date_bounds["from"] > date_bounds["to"]
    ):
        errors.append("search_inverted_date_bounds")
    if not has_dated_scores and (
        date_bounds["from"] is not None
        or date_bounds["to"] is not None
        or filters["sort"] == "date"
    ):
        errors.append("search_dates_unavailable")

    try:
        page = int(request.args.get("page", "1"))
        if page < 1:
            raise ValueError
    except ValueError:
        page = 1
        errors.append("search_invalid_page")

    matching = []
    if not errors:
        source_categories = (
            [filters["category"]]
            if filters["category"] != "all"
            else categories
        )
        query = filters["q"].casefold()
        country = filters["country"].upper()
        for category in source_categories:
            for score in all_leaderboards[category]:
                user = str(score.get("user") or score.get("username") or "")
                beatmap = str(score.get("map") or "")
                if (
                    query
                    and query not in user.casefold()
                    and query not in beatmap.casefold()
                ):
                    continue
                if country and str(score.get("country") or "").upper() != country:
                    continue
                pp = float(score.get("pp") or 0)
                accuracy = float(score.get("acc") or 0)
                if bounds["min_pp"] is not None and pp < bounds["min_pp"]:
                    continue
                if bounds["max_pp"] is not None and pp > bounds["max_pp"]:
                    continue
                if bounds["min_acc"] is not None and accuracy < bounds["min_acc"]:
                    continue
                if bounds["max_acc"] is not None and accuracy > bounds["max_acc"]:
                    continue
                timestamp = _score_timestamp(score)
                if date_bounds["from"] is not None or date_bounds["to"] is not None:
                    if timestamp is None:
                        continue
                    score_date = datetime.fromtimestamp(timestamp, timezone.utc).date()
                    if (
                        date_bounds["from"] is not None
                        and score_date < date_bounds["from"]
                    ):
                        continue
                    if (
                        date_bounds["to"] is not None
                        and score_date > date_bounds["to"]
                    ):
                        continue
                result = score.copy()
                result["category"] = category
                result["_timestamp"] = timestamp
                matching.append(result)

        sort_key = {
            "pp": lambda score: float(score.get("pp") or 0),
            "acc": lambda score: float(score.get("acc") or 0),
            "date": lambda score: score["_timestamp"] or 0,
        }[filters["sort"]]
        if filters["sort"] == "date":
            dated = [score for score in matching if score["_timestamp"] is not None]
            undated = [score for score in matching if score["_timestamp"] is None]
            matching = sorted(
                dated, key=sort_key, reverse=filters["direction"] == "desc"
            ) + undated
        else:
            matching.sort(key=sort_key, reverse=filters["direction"] == "desc")

    result_count = len(matching)
    per_page = 50
    page_count = max(1, math.ceil(result_count / per_page))
    page = min(page, page_count)
    page_scores = matching[(page - 1) * per_page : page * per_page]
    filter_params = {key: value for key, value in filters.items() if value}
    previous_url = (
        url_for("advanced_search", **{**filter_params, "page": page - 1})
        if page > 1
        else None
    )
    next_url = (
        url_for("advanced_search", **{**filter_params, "page": page + 1})
        if page < page_count
        else None
    )
    return render_template(
        "advanced_search.html",
        categories=categories,
        countries=countries,
        has_dated_scores=has_dated_scores,
        filters=filters,
        errors=errors,
        scores=page_scores,
        result_count=result_count,
        page=page,
        page_count=page_count,
        previous_url=previous_url,
        next_url=next_url,
    )


# --- LEADERBOARD SIDE ---
@app.route("/leaderboard/<mod_filter>")
def index(mod_filter="OVERALL"):
    mod_filter = mod_filter.upper()
    all_leaderboards, all_stats = load_combined_data()
    all_player_names = _collect_all_players(all_leaderboards)

    scores = all_leaderboards.get(mod_filter, [])
    stats = all_stats.get(mod_filter, [])
    search_query = request.args.get("q", "").strip()
    search_lower = search_query.lower()

    if search_lower:
        filtered_scores = [
            s
            for s in scores
            if search_lower in s.get("user", "").lower()
            or search_lower in s.get("map", "").lower()
        ]
    else:
        filtered_scores = scores[:100]

    return render_template(
        "index.html",
        scores=filtered_scores,
        stats=stats,
        current_mod=mod_filter,
        search_query=search_query,
        all_players=all_player_names,
    )


# --- SPILLER PROFIL SIDE ---
@app.route("/player/<username>")
def player_profile(username):
    all_leaderboards, _ = load_combined_data()
    player_scores = []
    seen_combinations = {}
    unique_categories = set()

    for mod_cat, scores in all_leaderboards.items():
        if mod_cat == "OVERALL":
            continue

        for s in scores:
            current_user = s.get("user") or ""
            if current_user.lower() == username.lower():
                unique_categories.add(mod_cat)
                key = (s.get("beatmap_id"), mod_cat)
                existing = seen_combinations.get(key)
                if existing is None or s["pp"] > existing["pp"]:
                    s_meta = s.copy()
                    s_meta["category"] = mod_cat
                    s_meta["global_rank"] = s.get("rank", 0)
                    seen_combinations[key] = s_meta

    player_scores = sorted(
        seen_combinations.values(), key=lambda x: x.get("pp", 0), reverse=True
    )
    first_place_count = sum(1 for s in player_scores if s.get("global_rank") == 1)
    best_rank = min((s["global_rank"] for s in player_scores if s.get("global_rank")), default=None)
    display_name = player_scores[0]["user"] if player_scores else username

    return render_template(
        "player.html",
        username=display_name,
        scores=player_scores,
        category_count=len(unique_categories),
        first_place_count=first_place_count,
        best_rank=best_rank,
    )


# --- PROCES SIDE ---
@app.route("/process")
def process():
    return render_template("process.html")


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes")
    port = int(os.environ.get("PORT", 5001))
    app.run(debug=debug_mode, host="0.0.0.0", port=port)

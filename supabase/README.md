# Supabase setup

Apply the SQL migration in `migrations/` to the Supabase project, then configure
the Flask service with these environment variables:

- `SUPABASE_URL`: the project URL.
- `SUPABASE_SERVICE_ROLE_KEY`: the server-only service role key. Never expose it
  to the browser or commit it to the repository.
- `SUPABASE_ANON_KEY`: the publishable/anon key used only by the public Realtime
  subscription on the home page.
- `DATABASE_URL`: optional direct PostgreSQL connection string used for migrations
  and the seed/import script. Keep it server-only.

With the existing JSON leaderboards in place, import them with:

```sh
cd "OSU WEB"
python3 seed_supabase.py
```

The importer atomically replaces the `seed` snapshot and upserts current score
values. It can safely be rerun. When the service role variables are absent, the
Flask app continues to use the JSON files for local development.

The scheduled GitHub Actions scanner also syncs refreshed JSON scores to
Supabase. Configure repository secrets `SUPABASE_URL` and
`SUPABASE_SERVICE_ROLE_KEY` so that step can write to the project.

## Live score ingestion

Install the requirements and run the worker as a separate always-on process:

```sh
cd "OSU WEB"
python3 ingest_worker.py
```

It consumes the public [osu! score cache](https://github.com/kaysting/osu-score-cache)
Socket.IO feed and uses its timestamp API for reconnect catch-up. The worker
stores configured specialist mod categories and standard scores at or above
`OSU_HIGH_PP_THRESHOLD` (default: 500pp). The cache is a best-effort service,
not a durable archive; it retains up to 30 days and does not guarantee
availability or data retention. The worker starts at the current cache head on
first run rather than importing the cache's entire history.

The `20261226211146_live_score_ingestion.sql` and
`20261226212043_replace_seed_snapshot.sql` migrations provide the worker's
highest-PP upsert and the atomic seed refresh used by GitHub Actions. The
`20261226231300_score_identity_and_player_name_sync.sql` migration stores the
osu! score ID as a secondary uniqueness check, rejects duplicate IDs per
category, and keeps denormalized score names/countries synchronized with player
metadata.

Scores from the feed do not include player or beatmap metadata. Existing seeded
player names/countries are preserved; new users/maps display ID-based labels
until metadata is added from an authorized source.

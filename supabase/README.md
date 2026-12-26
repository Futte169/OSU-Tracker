# Supabase setup

Apply the SQL migration in `migrations/` to the Supabase project, then configure
the Flask service with these environment variables:

- `SUPABASE_URL`: the project URL.
- `SUPABASE_SERVICE_ROLE_KEY`: the server-only service role key. Never expose it
  to the browser or commit it to the repository.
- `SUPABASE_ANON_KEY`: the publishable/anon key used only by the public Realtime
  subscription on the home page.

With the existing JSON leaderboards in place, import them with:

```sh
cd "OSU WEB"
python3 seed_supabase.py
```

The importer batches and upserts players and scores, so it can safely be rerun
after an interrupted import. When the service role variables are absent, the
Flask app continues to use the JSON files for local development.

The osu! API documentation discourages mass score polling and use by AI agents.
This integration intentionally does not include a global score poller or
arbitrary-player refresh endpoint.

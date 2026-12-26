-- OSU-Tracker initial schema

create table if not exists public.players (
    user_id bigint primary key,
    username text not null,
    country text not null default '',
    last_refreshed_at timestamptz,
    updated_at timestamptz not null default now()
);

create index if not exists players_username_lower_idx
    on public.players (lower(username));

create table if not exists public.scores (
    id bigint generated always as identity primary key,
    user_id bigint not null references public.players(user_id) on delete cascade,
    username text not null,
    country text not null default '',
    beatmap_id bigint not null,
    beatmapset_id bigint,
    map_title text not null,
    category text not null,
    mods text not null default '',
    pp double precision not null,
    acc double precision not null,
    ended_at timestamptz,
    source text not null default 'seed',
    updated_at timestamptz not null default now(),
    constraint scores_user_beatmap_category_uniq unique (user_id, beatmap_id, category)
);

create index if not exists scores_category_pp_idx
    on public.scores (category, pp desc);

create index if not exists scores_ended_at_idx
    on public.scores (ended_at desc nulls last, pp desc);

create index if not exists scores_user_pp_idx
    on public.scores (user_id, pp desc);

create index if not exists scores_country_category_pp_idx
    on public.scores (country, category, pp desc);

create index if not exists scores_beatmap_id_idx
    on public.scores (beatmap_id);

create table if not exists public.ingest_state (
    source text primary key,
    cursor_string text,
    last_seen_score_id bigint,
    last_run_at timestamptz not null default now(),
    scores_ingested bigint not null default 0,
    metadata jsonb not null default '{}'::jsonb
);

-- Enable Row Level Security on every table in public
alter table public.players enable row level security;
alter table public.scores enable row level security;
alter table public.ingest_state enable row level security;

-- Public read-only access for leaderboard data (writes go through service_role only)
revoke all on public.players from anon, authenticated;
revoke all on public.scores from anon, authenticated;
revoke all on public.ingest_state from anon, authenticated;

grant select on public.players to anon, authenticated;
grant select on public.scores to anon, authenticated;

create policy "Public read access on players"
    on public.players for select
    to anon, authenticated
    using (true);

create policy "Public read access on scores"
    on public.scores for select
    to anon, authenticated
    using (true);

-- Enable Supabase Realtime postgres_changes on scores
do $$
begin
    if not exists (
        select 1
        from pg_publication_tables
        where pubname = 'supabase_realtime'
          and schemaname = 'public'
          and tablename = 'scores'
    ) then
        alter publication supabase_realtime add table public.scores;
    end if;
end $$;

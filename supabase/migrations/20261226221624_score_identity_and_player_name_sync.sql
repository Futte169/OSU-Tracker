alter table public.scores
    add column if not exists osu_score_id bigint;

create unique index if not exists scores_osu_score_id_category_uniq
    on public.scores (osu_score_id, category)
    where osu_score_id is not null;

create or replace function public.sync_score_player_metadata()
returns trigger
language plpgsql
set search_path = public, pg_temp
as $$
begin
    update public.scores
    set username = new.username,
        country = new.country,
        updated_at = now()
    where user_id = new.user_id
      and (
          username is distinct from new.username
          or country is distinct from new.country
      );
    return new;
end;
$$;

drop trigger if exists sync_score_player_metadata on public.players;
create trigger sync_score_player_metadata
after update of username, country on public.players
for each row
when (
    old.username is distinct from new.username
    or old.country is distinct from new.country
)
execute function public.sync_score_player_metadata();

update public.scores as score
set username = player.username,
    country = player.country,
    updated_at = now()
from public.players as player
where score.user_id = player.user_id
  and (
      score.username is distinct from player.username
      or score.country is distinct from player.country
  );

create or replace function public.ingest_live_scores(score_batch jsonb)
returns bigint
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    affected_rows bigint;
begin
    insert into public.scores (
        user_id,
        osu_score_id,
        username,
        country,
        beatmap_id,
        beatmapset_id,
        map_title,
        category,
        mods,
        pp,
        acc,
        ended_at,
        source
    )
    select
        row_data.user_id,
        row_data.osu_score_id,
        player.username,
        player.country,
        row_data.beatmap_id,
        row_data.beatmapset_id,
        row_data.map_title,
        row_data.category,
        row_data.mods,
        row_data.pp,
        row_data.acc,
        row_data.ended_at,
        row_data.source
    from jsonb_to_recordset(score_batch) as row_data(
        user_id bigint,
        osu_score_id bigint,
        username text,
        country text,
        beatmap_id bigint,
        beatmapset_id bigint,
        map_title text,
        category text,
        mods text,
        pp double precision,
        acc double precision,
        ended_at timestamptz,
        source text
    )
    join public.players as player on player.user_id = row_data.user_id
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
    where excluded.pp > public.scores.pp;

    get diagnostics affected_rows = row_count;
    return affected_rows;
end;
$$;

revoke all on function public.ingest_live_scores(jsonb)
    from public, anon, authenticated;
grant execute on function public.ingest_live_scores(jsonb) to service_role;

create or replace function public.replace_seed_snapshot(
    player_rows jsonb,
    score_rows jsonb
)
returns bigint
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    affected_rows bigint;
    player_count bigint;
begin
    insert into public.players (user_id, username, country)
    select row_data.user_id, row_data.username, row_data.country
    from jsonb_to_recordset(player_rows) as row_data(
        user_id bigint,
        username text,
        country text
    )
    on conflict (user_id) do update set
        username = excluded.username,
        country = excluded.country,
        updated_at = now();

    get diagnostics player_count = row_count;

    delete from public.scores
    where source in ('seed', 'seed-local');

    insert into public.scores (
        user_id,
        osu_score_id,
        username,
        country,
        beatmap_id,
        beatmapset_id,
        map_title,
        category,
        mods,
        pp,
        acc,
        ended_at,
        source
    )
    select
        row_data.user_id,
        row_data.osu_score_id,
        player.username,
        player.country,
        row_data.beatmap_id,
        row_data.beatmapset_id,
        row_data.map_title,
        row_data.category,
        row_data.mods,
        row_data.pp,
        row_data.acc,
        row_data.ended_at,
        row_data.source
    from jsonb_to_recordset(score_rows) as row_data(
        user_id bigint,
        osu_score_id bigint,
        username text,
        country text,
        beatmap_id bigint,
        beatmapset_id bigint,
        map_title text,
        category text,
        mods text,
        pp double precision,
        acc double precision,
        ended_at timestamptz,
        source text
    )
    join public.players as player on player.user_id = row_data.user_id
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
        updated_at = now();

    get diagnostics affected_rows = row_count;

    insert into public.ingest_state (
        source,
        last_run_at,
        scores_ingested,
        metadata
    )
    values (
        'seed-sync',
        now(),
        affected_rows,
        jsonb_build_object('players', player_count, 'scores', affected_rows)
    )
    on conflict (source) do update set
        last_run_at = excluded.last_run_at,
        scores_ingested = excluded.scores_ingested,
        metadata = excluded.metadata;

    return affected_rows;
end;
$$;

revoke all on function public.replace_seed_snapshot(jsonb, jsonb)
    from public, anon, authenticated;
grant execute on function public.replace_seed_snapshot(jsonb, jsonb)
    to service_role;

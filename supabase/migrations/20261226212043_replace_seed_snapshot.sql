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
        row_data.username,
        row_data.country,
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
    on conflict (user_id, beatmap_id, category) do update set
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

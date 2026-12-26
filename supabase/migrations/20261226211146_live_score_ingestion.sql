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
    from jsonb_to_recordset(score_batch) as row_data(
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
        updated_at = now()
    where excluded.pp > public.scores.pp;

    get diagnostics affected_rows = row_count;
    return affected_rows;
end;
$$;

revoke all on function public.ingest_live_scores(jsonb) from public, anon, authenticated;
grant execute on function public.ingest_live_scores(jsonb) to service_role;

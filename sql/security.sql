-- Supabase API access: everything in the public schema is READ-ONLY for the public website.
--
-- The website uses Supabase's public key, which connects as the 'anon' role ('authenticated'
-- for signed-in users). Supabase grants those roles full access to new tables and views by
-- default, and analysis.sql recreates its views on every run, so this file runs last, on
-- every run.
--
-- The scraper connects as the tables' owner (postgres), which row-level security does not
-- apply to, so scraping is unaffected. Locally (no anon/authenticated roles) this only
-- enables row-level security.

do $$
declare
    r record;
    has_roles boolean := exists (select 1 from pg_roles where rolname = 'anon')
                     and exists (select 1 from pg_roles where rolname = 'authenticated');
begin
    for r in
        select c.relname, c.relkind
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm')
    loop
        if r.relkind in ('r', 'p') then
            execute format('alter table public.%I enable row level security', r.relname);
            if has_roles then
                execute format('drop policy if exists public_read on public.%I', r.relname);
                execute format('create policy public_read on public.%I for select to anon, authenticated using (true)',
                               r.relname);
            end if;
        end if;
        if has_roles then
            execute format('revoke all on public.%I from anon, authenticated', r.relname);
            execute format('grant select on public.%I to anon, authenticated', r.relname);
        end if;
    end loop;

    if has_roles then
        execute 'revoke all on all sequences in schema public from anon, authenticated';
        -- Rebuilding the summaries is for the scraper only.
        execute 'revoke all on function public.refresh_analysis() from public, anon, authenticated';
        -- New tables/views made later by the scraper start without public write access.
        execute 'alter default privileges in schema public revoke insert, update, delete, truncate, references, trigger on tables from anon, authenticated';
        execute 'alter default privileges in schema public revoke all on sequences from anon, authenticated';
    end if;
end $$;

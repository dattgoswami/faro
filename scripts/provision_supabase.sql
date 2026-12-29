-- Faro Supabase provisioning (specs/04 §6.2, specs/08 §7).
-- Run once in the Supabase SQL editor AFTER `alembic upgrade head` has created the tables.
-- Then put the faro_app DSN in the `faro-db` Modal secret:
--   postgresql://faro_app:<password>@db.<ref>.supabase.co:5432/postgres?sslmode=require
-- NEVER use the Supabase service_role key at runtime — it bypasses these grants.

create role faro_app login password :'faro_app_password';  -- psql: -v faro_app_password='...'
grant usage on schema public to faro_app;

-- data tables: normal read/write
grant select, insert, update on
  sources, runs, items, triage_results, stories, seen_stories, briefings to faro_app;

-- the ONLY delete grant: the 7-day body purge (specs/04 §7)
grant select, insert, update, delete on item_bodies to faro_app;

-- audit: append-only at the grant level
grant select, insert on audit_log to faro_app;
grant usage on all sequences in schema public to faro_app;

-- belt-and-braces: block trigger even for a mis-provisioned role
create or replace function audit_log_block_mutation() returns trigger as $$
begin
  raise exception 'audit_log is append-only (blocked %)', tg_op;
end $$ language plpgsql;

drop trigger if exists audit_log_no_mutation on audit_log;
create trigger audit_log_no_mutation
  before update or delete on audit_log
  for each row execute function audit_log_block_mutation();

-- startup assertion support: Faro checks `select current_user` = 'faro_app'

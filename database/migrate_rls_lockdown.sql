-- Locks down scores and the exam question bank so students can't write them directly.
-- Run in the Supabase SQL editor AFTER the backend that writes these tables with the
-- service-role key is deployed; with the old backend, grading and exams stop saving.
-- Safe to run more than once.

begin;

-- ---------------------------------------------------------------------------
-- Graded attempts, proficiency and exams: read own rows only. Only the backend
-- (service role, which bypasses RLS) may write them, so a student can't mark a problem
-- correct, set their own proficiency, add exam questions, or pass an exam via the API.
-- ---------------------------------------------------------------------------
drop policy if exists "user_problem_attempt: insert own"       on public.user_problem_attempt;
drop policy if exists "proficiency: insert own"                on public.proficiency;
drop policy if exists "proficiency: update own"                on public.proficiency;
drop policy if exists "proficiency_exam_question: insert"      on public.proficiency_exam_question;
drop policy if exists "proficiency_exam_attempt: insert own"   on public.proficiency_exam_attempt;
drop policy if exists "proficiency_exam_attempt: update own"   on public.proficiency_exam_attempt;
drop policy if exists "proficiency_exam_response: insert own"  on public.proficiency_exam_response;

-- ---------------------------------------------------------------------------
-- users: match on auth_uid. Matching on email is kept only for legacy (pre-Supabase-Auth)
-- rows whose auth_uid isn't a live auth account, so sign-in can still link them forward.
-- ---------------------------------------------------------------------------
create or replace function public.users_row_is_unlinked(row_auth_uid text)
returns boolean
language sql
stable
security definer
set search_path = public, auth
as $$
  select row_auth_uid is null
      or not exists (select 1 from auth.users a where a.id::text = row_auth_uid)
$$;

revoke all on function public.users_row_is_unlinked(text) from public, anon;
grant execute on function public.users_row_is_unlinked(text) to authenticated;

drop policy if exists "users: read own row" on public.users;
create policy "users: read own row" on public.users
  for select to authenticated
  using (
    auth_uid = auth.uid()::text
    or (email = (auth.jwt() ->> 'email') and public.users_row_is_unlinked(auth_uid))
  );

drop policy if exists "users: update own row" on public.users;
create policy "users: update own row" on public.users
  for update to authenticated
  using (
    auth_uid = auth.uid()::text
    or (email = (auth.jwt() ->> 'email') and public.users_row_is_unlinked(auth_uid))
  )
  with check (email = (auth.jwt() ->> 'email') and auth_uid = auth.uid()::text);

-- "users: insert own row" is unchanged.

-- ---------------------------------------------------------------------------
-- current_app_user_id(): policies need it for signed-in users only.
-- ---------------------------------------------------------------------------
revoke all on function public.current_app_user_id() from public, anon;
grant execute on function public.current_app_user_id() to authenticated;

-- ---------------------------------------------------------------------------
-- anon: no policy grants it any rows, so drop its table access too (hides the schema
-- from signed-out callers), including for tables created later.
-- ---------------------------------------------------------------------------
revoke all on all tables    in schema public from anon;
revoke all on all sequences in schema public from anon;
alter default privileges for role postgres in schema public revoke all on tables    from anon;
alter default privileges for role postgres in schema public revoke all on sequences from anon;
alter default privileges for role postgres in schema public revoke execute on functions from anon;

commit;

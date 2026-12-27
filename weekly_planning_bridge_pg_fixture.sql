-- Isolated synthetic test schema; NEVER run on a classroom database.
create table public.classes(class_id uuid primary key, class_name text not null, active boolean not null default true);
create table public.weekly_planning_drafts(class_id uuid not null references public.classes, week_start date not null, plan jsonb not null, revision integer not null default 1, updated_at timestamptz default clock_timestamp(), primary key(class_id,week_start));
create table public.warmup_sets(warmup_set_id uuid primary key, class_id uuid not null, warmup_date date not null, question_one jsonb, question_two jsonb);
create table public.weekly_quiz_sets(quiz_id uuid primary key, class_id uuid not null, quiz_date date not null, questions jsonb, assignment_name text, category_code text, max_score numeric);
create table public.students(student_id uuid primary key, is_test boolean not null);
create table public.warmup_answers(warmup_set_id uuid, student_id uuid);
create table public.weekly_quiz_answers(quiz_id uuid, student_id uuid);
-- Existing RPC definitions captured via catalog metadata; no classroom data.
CREATE OR REPLACE FUNCTION public.tdfc_save_week_plan(p_class_id uuid, p_week_start date, p_expected_revision integer, p_plan jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare saved public.weekly_planning_drafts;
begin
    if p_expected_revision < 0 or jsonb_typeof(p_plan) <> 'object'
       or p_plan->>'class_id' is distinct from p_class_id::text
       or p_plan->>'week_start' is distinct from p_week_start::text then
        raise exception 'Invalid weekly plan identity.';
    end if;
    if p_expected_revision = 0 then
        insert into public.weekly_planning_drafts(class_id, week_start, plan)
        values(p_class_id, p_week_start, p_plan) on conflict do nothing returning * into saved;
    else
        update public.weekly_planning_drafts set plan=p_plan, revision=revision+1, updated_at=clock_timestamp()
        where class_id=p_class_id and week_start=p_week_start and revision=p_expected_revision
        returning * into saved;
    end if;
    if saved.class_id is null then
        raise exception 'This draft changed in another session. Reload the saved draft before saving again.';
    end if;
    return to_jsonb(saved);
end $function$
;
CREATE OR REPLACE FUNCTION public.tdfc_week_assignments(p_class_id uuid, p_week_start date)
 RETURNS jsonb
 LANGUAGE plpgsql
 STABLE
 SET search_path TO 'public', 'pg_temp'
AS $function$
declare snapshots jsonb := '[]'; snapshot jsonb; i integer;
begin
    for i in 0..4 loop
        snapshot := null;
        if i < 4 then
            select jsonb_build_object('id',warmup_set_id,'questions',jsonb_build_array(question_one,question_two))
            into snapshot from public.warmup_sets where class_id=p_class_id and warmup_date=p_week_start+i;
        else
            select jsonb_build_object('id',quiz_id,'questions',questions,'assignment_name',assignment_name,
                                     'category_code',category_code,'max_score',max_score)
            into snapshot from public.weekly_quiz_sets where class_id=p_class_id and quiz_date=p_week_start+i;
        end if;
        snapshots := snapshots || jsonb_build_array(snapshot);
    end loop;
    return snapshots;
end $function$
;
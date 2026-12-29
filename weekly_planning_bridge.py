"""Teacher-approved, curriculum-only draft transfer. Never publishes assignments.

The manual importer and the connected ChatGPT SQL workflow share this module.
The SQL generator targets existing restricted RPCs; no schema changes or keys.
"""
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from uuid import UUID
from weekly_planning_images import (PENDING, MAX_IMAGE_PACKAGE_BYTES, MAX_SQL_BYTES, MAX_DRAFT_IMAGE_BYTES,
                                    prepare_image, pending_entries, without_pending)
from question_images import upload_verified_bridge_image

from fact_engine import current_daily_date
from indiana_math_standards import BY_CODE
from weekly_planning import (normalize_question, plan_from_snapshots,
                             load_published_week, blank_question)

TRACKS = {"on-level": (1, 3), "advanced": (2,)}
QUESTION_FIELDS = {"prompt", "question_type", "correct_answer", "standard_code",
                   "accepted_answers", "options", "label_options", "correct_label",
                   "correct_answer_two", "accepted_answers_two", "compare_left",
                   "compare_right", "order_items", "order_direction"}
LIST_FIELDS = {"accepted_answers", "options", "label_options", "accepted_answers_two", "order_items"}
MAX_BYTES = 128_000


def _keys(obj, allowed, required=()):
    if not isinstance(obj, dict) or set(obj) - set(allowed) or set(required) - set(obj):
        raise ValueError("Unexpected or missing fields in transfer package.")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("Invalid JSON constant.")


def parse_package(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_IMAGE_PACKAGE_BYTES:
        raise ValueError("Transfer exceeds the maximum JSON package size.")
    p = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    _keys(p, {"schema", "week_start", "track", "blocks", "updates"}, {"schema", "week_start", "track", "updates"})
    if type(p["schema"]) is not int or p["schema"] not in (1, 2) or not isinstance(p["track"], str) or p["track"] not in TRACKS:
        raise ValueError("Use transfer schema 1 or 2 and on-level or advanced track.")
    if p["schema"] == 1 and len(raw.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Schema 1 transfer must be at most 128 KB.")
    week = date.fromisoformat(p["week_start"])
    if week.isoformat() != p["week_start"] or week.weekday() != 0:
        raise ValueError("Week start must be an ISO Monday.")
    blocks = p.get("blocks", list(TRACKS[p["track"]]))
    if not isinstance(blocks, list) or not blocks or any(type(b) is not int or b not in TRACKS[p["track"]] for b in blocks) or len(set(blocks)) != len(blocks):
        raise ValueError("Blocks must match the selected planning track.")
    if not isinstance(p["updates"], list) or not 1 <= len(p["updates"]) <= 5:
        raise ValueError("Specify one to five activity updates.")
    seen = set()
    image_bytes = 0
    for u in p["updates"]:
        _keys(u, {"date", "questions", "enabled"}, {"date"})
        day = date.fromisoformat(u["date"])
        i = (day - week).days
        if day.isoformat() != u["date"] or i not in range(5) or i in seen:
            raise ValueError("Each activity must have a unique Monday–Friday date within the selected week.")
        seen.add(i)
        if "enabled" in u and type(u["enabled"]) is not bool:
            raise ValueError("Enabled must be true or false.")
        questions = u.get("questions", {})
        if not isinstance(questions, dict) or (not questions and "enabled" not in u):
            raise ValueError("Specify question slots or an explicit enabled setting.")
        if questions and u.get("enabled") is False:
            raise ValueError("Do not supply questions for a disabled day.")
        assets = {}
        for slot, q in questions.items():
            if slot not in {str(n) for n in range(1, 6 if i == 4 else 3)}:
                raise ValueError("Invalid question slot for this activity.")
            _keys(q, QUESTION_FIELDS | ({"image"} if p["schema"] == 2 else set()),
                  {"prompt", "question_type", "correct_answer", "standard_code"})
            has_image = "image" in q
            if has_image:
                path, alt, asset = prepare_image(q.pop("image"), day, "quiz" if i == 4 else "igniter", int(slot))
                assets[path] = asset
                encoded = asset["data_base64"]
                image_bytes += len(encoded) * 3 // 4 - encoded.count("=")
                if image_bytes > MAX_DRAFT_IMAGE_BYTES:
                    raise ValueError("Image package exceeds 256 KiB after normalization.")
            for k, value in q.items():
                if k in LIST_FIELDS:
                    if not isinstance(value, list) or len(value) > 50 or any(not isinstance(x, str) or len(x) > 2000 for x in value):
                        raise ValueError("Invalid answer list.")
                elif not isinstance(value, str) or len(value) > 2000:
                    raise ValueError("Question fields must be text.")
            if len(q["prompt"]) > (2000 if i == 4 else 1000):
                raise ValueError("Question prompt exceeds the existing database limit.")
            code = q["standard_code"]
            if code not in BY_CODE or (i == 4 and BY_CODE[code].grade not in {5, 6, 7}):
                raise ValueError("Select a valid Indiana standard supported by this activity.")
            q["standard_description"] = BY_CODE[code].description
            if has_image:
                q.update(image_path=path, image_alt=alt)
            questions[slot] = normalize_question(q, "quiz" if i == 4 else "igniter", int(slot))
        u["questions"] = questions
        if assets:
            u[PENDING] = assets
    p["blocks"] = sorted(blocks)
    return p


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _block_map(classes, blocks):
    result = {}
    for b in blocks:
        matches = [str(c.class_id) for c in classes if c.class_name == f"Block {b}"]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one active Block {b}.")
        result[b] = matches[0]
    return result


def _assignment_locked(store, row, i):
    if not row:
        return False
    if not hasattr(store, "client"):
        return bool(store.weekly_quiz_locked(row["id"]) if i == 4 else store.warmup_set_locked(row["id"]))
    # The legacy planner lock readers fetch student IDs internally. The import
    # bridge only needs a Boolean, so use a HEAD count with an inner FK join.
    # No student rows or identifiers are returned to the transfer workflow.
    table, key = ("weekly_quiz_answers", "quiz_id") if i == 4 else ("warmup_answers", "warmup_set_id")
    response = (store.client.table(table)
                .select(f"{key},students!{table}_student_id_fkey!inner(is_test)", count="exact", head=True)
                .eq(key, str(row["id"])).eq("students.is_test", "false").limit(1).execute())
    if type(response.count) is not int or response.count < 0:
        raise ValueError("Cannot verify assignment lock status.")
    return response.count > 0


def store_snapshots(store, repository, package, *, today=None):
    week = date.fromisoformat(package["week_start"])
    snapshots = []
    for block, cid in _block_map(store.list_classes(), package["blocks"]).items():
        published = load_published_week(store, cid, week)
        prior = load_published_week(store, cid, week - timedelta(days=7))
        record = repository.load(cid, week)
        locked = [_assignment_locked(store, row, i) for i, row in enumerate(published)]
        snapshots.append({"block": block, "class_id": cid, "record": record,
                          "published": published, "prior": prior, "locked": locked})
    return snapshots


def _question_equal(a, b, kind, slot):
    try:
        return normalize_question(a, kind, slot) == b
    except (ValueError, TypeError, KeyError):
        return False


def prepare_transfer(package, snapshots, *, today=None):
    """Preview exact changes. A conflict is never permission to overwrite."""
    today = today or current_daily_date()
    week = date.fromisoformat(package["week_start"])
    if not isinstance(snapshots, list) or any(not isinstance(s, dict) or type(s.get("block")) is not int for s in snapshots):
        raise ValueError("Invalid block snapshots.")
    if sorted(s["block"] for s in snapshots) != package["blocks"]:
        raise ValueError("Snapshot did not resolve every requested block exactly once.")
    prepared = []
    seen_classes = set()
    for s in sorted(snapshots, key=lambda s: s["block"]):
        published, prior, locked = s["published"], s["prior"], s["locked"]
        if any(not isinstance(x, list) or len(x) != 5 for x in (published, prior, locked)) or any(type(x) is not bool for x in locked):
            raise ValueError("Incomplete assignment snapshot.")
        cid = str(s["class_id"])
        if str(UUID(cid)) != cid or cid in seen_classes:
            raise ValueError("Invalid or duplicate classroom identity.")
        seen_classes.add(cid)
        record = s["record"]
        if record is not None and (not isinstance(record, dict) or type(record.get("revision")) is not int
                                   or record["revision"] < 1
                                   or record.get("class_id", cid) != cid
                                   or record.get("week_start", week.isoformat()) != week.isoformat()):
            raise ValueError("Invalid draft revision or classroom identity.")
        plan = deepcopy(record["plan"]) if record else plan_from_snapshots(cid, week, published, prior, today=today)
        if plan["class_id"] != cid or plan["week_start"] != week.isoformat() or len(plan["days"]) != 5 or len(plan["baseline"]) != 5:
            raise ValueError("Saved plan identity or shape is invalid.")
        pending_entries(plan)
        changes, conflicts, blockers, touched, details = [], [], [], [], []
        for u in package["updates"]:
            i = (date.fromisoformat(u["date"]) - week).days
            day = plan["days"][i]
            kind = "quiz" if i == 4 else "igniter"
            if day["date"] != u["date"] or day["kind"] != kind or len(day["questions"]) != (5 if i == 4 else 2):
                raise ValueError("Saved activity shape does not match the planner.")
            if u["questions"] and not day.get("enabled", True) and u.get("enabled") is not True:
                blockers.append(f"{u['date']}: disabled day; explicitly enable it before importing questions")
                continue
            proposed = deepcopy(day)
            local_changes, local_conflicts, local_details = [], [], []
            proposed_assets = deepcopy(plan.get(PENDING, {}))
            for slot, q in u["questions"].items():
                j = int(slot) - 1
                old = day["questions"][j]
                if _question_equal(old, q, kind, int(slot)):
                    continue
                label = f"{u['date']} Q{slot}"
                local_changes.append(label)
                local_details.append({"label": label, "before": deepcopy(old), "after": deepcopy(q)})
                if any(value != blank_question().get(key) and (value or key in blank_question())
                       for key, value in old.items() if key != "slot"):
                    local_conflicts.append(label)
                proposed["questions"][j] = deepcopy(q)
                # A replacement affects only this explicitly targeted slot.
                proposed_assets.pop(old.get("image_path", ""), None)
                path = q.get("image_path", "")
                if path in u.get(PENDING, {}):
                    proposed_assets[path] = deepcopy(u[PENDING][path])
            if "enabled" in u and u["enabled"] != day.get("enabled", True):
                label = f"{u['date']} enabled"
                local_changes.append(label)
                local_details.append({"label": label, "before": day.get("enabled", True), "after": u["enabled"]})
                if record or published[i]:
                    local_conflicts.append(label)
                proposed["enabled"] = u["enabled"]
            if not local_changes:
                continue
            if date.fromisoformat(u["date"]) < today or locked[i] is True:
                blockers.append(f"{u['date']}: past or started assignment")
                continue
            if plan["baseline"][i] != published[i]:
                blockers.append(f"{u['date']}: published content changed; reload and review the saved week")
                continue
            if published[i]:
                local_conflicts.extend(x for x in local_changes if x not in local_conflicts)
            # Never enable a deliberately disabled day without an explicit setting.
            plan["days"][i] = proposed
            if proposed_assets:
                plan[PENDING] = proposed_assets
            else:
                plan.pop(PENDING, None)
            changes.extend(local_changes)
            details.extend(local_details)
            conflicts.extend(local_conflicts)
            touched.append(i)
            field = "quiz_standards" if i == 4 else "standards"
            for q in u["questions"].values():
                code = q["standard_code"]
                if code not in plan[field]:
                    plan[field].append(code)
            if not record:
                grade_field = "quiz_grade" if i == 4 else "grade"
                codes = [q.get("standard_code") for q in proposed["questions"] if q.get("standard_code")]
                if codes:
                    plan[grade_field] = BY_CODE[codes[0]].grade if codes[0] in BY_CODE and BY_CODE[codes[0]].grade in {5,6,7} else plan[grade_field]
        pending_entries(plan)
        prepared.append({"block": s["block"], "class_id": cid, "revision": record["revision"] if record else 0,
                         "published": published, "plan": plan, "changes": changes,
                         "conflicts": conflicts, "blockers": blockers, "details": details, "touched": sorted(set(touched))})
    envelope = {"week_start": week.isoformat(), "track": package["track"],
                "blocks": package["blocks"], "package_digest": _digest(package), "items": prepared}
    return {**envelope, "digest": _digest(envelope)}


def check_approval(preview, approval=None):
    _keys(preview, {"week_start", "track", "blocks", "package_digest", "items", "digest"},
          {"week_start", "track", "blocks", "package_digest", "items", "digest"})
    if preview["digest"] != _digest({k: v for k, v in preview.items() if k != "digest"}):
        raise ValueError("Preview content changed.")
    if any(x["blockers"] for x in preview["items"]):
        raise ValueError("Resolve blocked activities before saving.")
    if any(x["conflicts"] for x in preview["items"]) and approval != preview["digest"]:
        raise ValueError("Explicit approval of this exact replacement preview is required.")


def save_store(store, repository, package, preview, *, approval=None):
    check_approval(preview, approval)
    fresh = prepare_transfer(package, store_snapshots(store, repository, package))
    if fresh["digest"] != preview["digest"]:
        raise ValueError("Drafts or assignments changed. Preview again.")
    results = []
    for item in fresh["items"]:
        block = item["block"]
        if not item["changes"]:
            results.append({"block": block, "status": "unchanged", **_pending_count(item["plan"])})
            continue
        # A different block can change after the first preflight (or after
        # another block saves). Recheck this block, then let the RPC enforce CAS.
        try:
            narrowed = {**package, "blocks": [block]}
            now_item = prepare_transfer(narrowed, store_snapshots(store, repository, narrowed))["items"][0]
            if now_item != item:
                results.append({"block": block, "status": "blocked — changed; preview again"})
                continue
        except Exception:
            results.append({"block": block, "status": "blocked — cannot verify; preview again"})
            continue
        try:
            record = repository.save(item["plan"], item["revision"])
            if record["plan"] != item["plan"] or record["revision"] != item["revision"] + 1:
                raise ValueError("The saved record did not match the proposed draft.")
            results.append({"block": block, "status": "saved", "revision": record["revision"], **_pending_count(record["plan"])})
        except Exception:
            # A timeout may have followed a committed save. Read back before retrying.
            try:
                record = repository.load(item["class_id"], date.fromisoformat(fresh["week_start"]))
                if record and record["plan"] == item["plan"] and record["revision"] == item["revision"] + 1:
                    results.append({"block": block, "status": "saved", "revision": record["revision"], **_pending_count(record["plan"])})
                    continue
            except Exception:
                pass
            results.append({"block": block, "status": "unconfirmed — reload before retrying"})
    return results


def _pending_count(plan):
    count = len(plan.get(PENDING, {}))
    return {"pending_images": count} if count else {}


def verify_transfer(preview, snapshots):
    """Compare replayed snapshots to the approved preview, including exact bytes.

    A materialized plan is accepted only if the sole extra revision removed
    the staged manifest; the teacher app performs the actual storage readback.
    Never label a mismatching or missing record as saved.
    """
    if preview.get("digest") != _digest({k: v for k, v in preview.items() if k != "digest"}):
        raise ValueError("Preview content changed.")
    if sorted(s["block"] for s in snapshots) != preview["blocks"]:
        raise ValueError("Verification snapshot must include exactly the target blocks.")
    records = {s["block"]: s for s in snapshots}
    results = []
    for item in preview["items"]:
        block, expected = item["block"], item["plan"]
        row = records[block]
        record = row["record"]
        status = {"block": block, "status": "unconfirmed"}
        if item["blockers"]:
            status["status"] = "blocked"
        elif row["class_id"] == item["class_id"] and row["published"] == item["published"]:
            revision = item["revision"] + bool(item["changes"])
            if record and record["revision"] == revision and record["plan"] == expected:
                pending_entries(record["plan"])
                status.update(status="saved" if item["changes"] else "unchanged",
                              revision=revision, **_pending_count(expected))
            elif not item["changes"] and not record and revision == 0:
                status["status"] = "unchanged"
            elif record and expected.get(PENDING) and record["revision"] == revision + 1:
                clean = without_pending(expected, pending_entries(expected))
                if record["plan"] == clean:
                    status.update(status="saved" if item["changes"] else "unchanged",
                                  revision=revision + 1, images_processed_by_app=True)
        results.append(status)
    return results


def materialize_images(store, repository, record, *, today=None):
    """Teacher-app only: resolve exact saved pending assets, never publish.

    Storage objects are immutable/content-addressed, so a failed or concurrent
    draft save can be retried without duplicating or deleting shared objects.
    """
    today = today or current_daily_date()
    plan = record["plan"]
    entries = pending_entries(plan)
    if not entries:
        return record
    cid = plan["class_id"]
    week = date.fromisoformat(plan["week_start"])

    def check_current():
        if repository.load(cid, week) != record:
            raise ValueError("Saved draft changed. Refresh it before preparing attachments.")
        classes = store.list_classes()
        matches = [c for c in classes if str(c.class_id) == cid and c.class_name in ("Block 1", "Block 2", "Block 3")]
        if len(matches) != 1 or sum(c.class_name == matches[0].class_name for c in classes) != 1:
            raise ValueError("Cannot verify the attachment classroom.")
        live = load_published_week(store, cid, week)
        for i in {entry[0] for entry in entries}:
            if date.fromisoformat(plan["days"][i]["date"]) < today:
                raise ValueError("An unprocessed attachment is for a past date. Refresh or retire past attachments.")
            if live[i] != plan["baseline"][i] or _assignment_locked(store, live[i], i):
                raise ValueError("Published or started work changed. Attachments were not applied.")

    check_current()
    for i, j, path, data in entries:
        day = date.fromisoformat(plan["days"][i]["date"])
        upload_verified_bridge_image(store, path, data, question_date=day,
                                     kind=plan["days"][i]["kind"], slot=j + 1)
    check_current()
    proposed = without_pending(plan, entries)
    try:
        saved = repository.save(proposed, record["revision"])
    except Exception:
        saved = repository.load(cid, week)
    if not saved or saved["revision"] != record["revision"] + 1 or saved["plan"] != proposed:
        raise ValueError("Attachment save could not be confirmed. Refresh the saved draft before retrying.")
    return saved


def retire_past_images(repository, record, *, today=None):
    """Explicit teacher action; discard only pending bytes for past dates.

    Keep past question text, answer, and path as historical draft content.
    Never change a published assignment or current/future pending images.
    """
    today = today or current_daily_date()
    plan = record["plan"]
    entries = [e for e in pending_entries(plan)
               if date.fromisoformat(plan["days"][e[0]]["date"]) < today]
    if not entries:
        return record
    proposed = without_pending(plan, entries)
    if repository.load(plan["class_id"], date.fromisoformat(plan["week_start"])) != record:
        raise ValueError("Saved draft changed. Refresh before retiring past attachments.")
    try:
        saved = repository.save(proposed, record["revision"])
    except Exception:
        saved = repository.load(plan["class_id"], date.fromisoformat(plan["week_start"]))
    if not saved or saved["revision"] != record["revision"] + 1 or saved["plan"] != proposed:
        raise ValueError("Retirement could not be confirmed. Refresh the saved draft.")
    return saved


def _sql_text(value):
    # Hex encoding avoids quote escaping, SQL injection and copy/paste ambiguity.
    return "convert_from(decode('" + str(value).encode("utf-8").hex() + "','hex'),'UTF8')"


def _sql_json(value):
    return _sql_text(json.dumps(value, ensure_ascii=False, allow_nan=False)) + "::jsonb"


def _lock_expr(cid, day, i):
    if i < 4:
        return f"""exists(select 1 from public.warmup_sets w join public.warmup_answers a using(warmup_set_id)
            join public.students s using(student_id) where w.class_id={cid} and w.warmup_date={day} and not s.is_test)"""
    return f"""exists(select 1 from public.weekly_quiz_sets w join public.weekly_quiz_answers a using(quiz_id)
            join public.students s using(student_id) where w.class_id={cid} and w.quiz_date={day} and not s.is_test)"""


def snapshot_sql(package):
    week = _sql_text(package["week_start"]) + "::date"
    names = ",".join(_sql_text(f"Block {b}") for b in package["blocks"])
    locks = ",".join(_lock_expr("c.class_id", f"({week}+{i})", i) for i in range(5))
    return f"""select substring(c.class_name from '[123]$')::int as block, c.class_id::text,
      (select to_jsonb(d) from public.weekly_planning_drafts d where d.class_id=c.class_id and d.week_start={week}) as record,
      public.tdfc_week_assignments(c.class_id,{week}) as published,
      public.tdfc_week_assignments(c.class_id,{week}-7) as prior,
      jsonb_build_array({locks}) as locked
      from public.classes c where c.active and c.class_name in ({names}) order by c.class_name;"""


def save_sql(preview, approval=None, *, package, snapshots, today=None):
    """One guarded existing-RPC call per selected block; no publish or raw table writes."""
    # Reconstruct from the original validated package and snapshot rather than
    # accepting arbitrary changes/conflicts/guards in a rehashed preview file.
    rebuilt = prepare_transfer(package, snapshots, today=today)
    if rebuilt != preview:
        raise ValueError("Preview no longer matches the original package and snapshot. Preview again.")
    check_approval(rebuilt, approval)
    result = []
    week = date.fromisoformat(preview["week_start"])
    w = _sql_text(week.isoformat()) + "::date"
    by_block = {s["block"]: s for s in snapshots}
    for item in preview["items"]:
        if not item["changes"]:
            continue
        block = item["block"]
        if block not in (1,2,3):
            raise ValueError("Unexpected block.")
        cid = _sql_text(str(UUID(item["class_id"]))) + "::uuid"
        guards = [f"exists(select 1 from public.classes where active and class_id={cid} and class_name={_sql_text(f'Block {block}')})",
                  f"(select count(*) from public.classes where active and class_name={_sql_text(f'Block {block}')}) = 1",
                  f"public.tdfc_week_assignments({cid},{w}) = {_sql_json(item['published'])}"]
        # A snapshot is not an authority: compare its complete before-image
        # against the database in addition to the RPC's revision check.
        draft_where = f"class_id={cid} and week_start={w}"
        source = by_block[block]["record"]
        if source is None:
            guards.append(f"not exists(select 1 from public.weekly_planning_drafts where {draft_where})")
        else:
            guards.append(f"exists(select 1 from public.weekly_planning_drafts where {draft_where} and revision={item['revision']} and plan={_sql_json(source['plan'])})")
        for i in item["touched"]:
            if i not in range(5):
                raise ValueError("Invalid touched day.")
            d = f"({w}+{i})"
            guards += [f"{d} >= (now() at time zone 'America/Indiana/Indianapolis')::date", f"not ({_lock_expr(cid,d,i)})"]
        predicate = " and ".join(guards)
        sql = f"""select case when {predicate} then
            public.tdfc_save_week_plan({cid},{w},{int(item['revision'])},{_sql_json(item['plan'])})
            else null end as saved_draft;"""
        if len(sql.encode("utf-8")) > MAX_SQL_BYTES:
            raise ValueError("Guarded save exceeds the connector payload limit; use a smaller approved image package.")
        result.append({"block": block, "sql": sql})
    return result


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("snapshot", "preview", "save", "verify"))
    parser.add_argument("input", help="Local temporary JSON file; never commit actual classroom plans.")
    parser.add_argument("--snapshot")
    parser.add_argument("--package", help="Original approved package, required for save.")
    parser.add_argument("--approval")
    args = parser.parse_args()
    raw = Path(args.input).read_text(encoding="utf-8")
    if args.action == "verify":
        if not args.snapshot:
            parser.error("verify requires a fresh --snapshot")
        print(json.dumps(verify_transfer(json.loads(raw, object_pairs_hook=_unique_pairs),
                                         json.loads(Path(args.snapshot).read_text(), object_pairs_hook=_unique_pairs)), indent=2))
    elif args.action == "save":
        if not args.package or not args.snapshot:
            parser.error("save requires --package and --snapshot")
        package = parse_package(Path(args.package).read_text(encoding="utf-8"))
        snapshots = json.loads(Path(args.snapshot).read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
        print(json.dumps(save_sql(json.loads(raw, object_pairs_hook=_unique_pairs), args.approval,
                                  package=package, snapshots=snapshots), indent=2))
    else:
        package = parse_package(raw)
        if args.action == "snapshot":
            print(snapshot_sql(package))
        else:
            print(json.dumps(prepare_transfer(package, json.loads(Path(args.snapshot).read_text())), indent=2))

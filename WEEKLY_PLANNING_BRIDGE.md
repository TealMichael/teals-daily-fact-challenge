# Weekly Planning Bridge — schema 1

This is a teacher-only, draft-only integration. It does not call the publication
function, change grading, create classes, access rosters, or deploy anything.
Use the existing Plan page to review, edit and publish. No extra Word or Igniter
PowerPoint is generated; the existing app presents the questions.

## Transfer contract

Create one package per approved planning track. On-level defaults to Blocks
1 and 3; advanced defaults to Block 2. Optional `blocks` may narrow the track.
Block 4 is never a destination. For a normal complete week include both slots on
each Monday–Thursday date and all five Friday slots. For a targeted revision,
include only requested dates and slots. Omitted fields/days/blocks stay untouched.
A holiday may be explicitly disabled with `"enabled": false` and no questions.
A previously disabled day needs explicit `"enabled": true` to import questions.

Synthetic example (partial, not a real lesson):

```json
{
  "schema": 1,
  "week_start": "2099-01-05",
  "track": "on-level",
  "blocks": [1, 3],
  "updates": [
    {
      "date": "2099-01-05",
      "questions": {
        "1": {
          "prompt": "Synthetic example: 2 + 3",
          "question_type": "Number",
          "correct_answer": "5",
          "standard_code": "5.CA.1"
        }
      }
    }
  ]
}
```

Questions use the existing app validators. Supported fields include accepted
answers, choice options, labels, second answers, compare operands and order
tiles. External image paths, arbitrary identity fields, student data and
unknown fields are rejected. Use only curriculum content. Verify mathematical
answers independently before uploading: the app validator verifies answer
format, not arbitrary mathematical correctness.

## Direct ChatGPT transfer (connected Supabase)

No app password, service key, student credentials, new table or public API
needed. Use the **already authenticated Supabase connector**, restricted in
workflow to project `wguivufwhacdluutlaiy`. The connector is privileged;
the workflow is not a new least-privilege credential. Never issue arbitrary
table writes or grant additional access. Download the reviewed bridge code
and its normal app Python dependencies into temporary local workspace, not
into a public commit containing actual lesson questions.

1. Confirm teacher approval of the question set, dates and target track.
2. Save that package as a temporary local JSON file. Run
   `python weekly_planning_bridge.py snapshot package.json`. Execute the
   emitted read-only SQL using the connected project. It returns curriculum
   drafts, dated assignment snapshots and lock booleans only; no student
   records, identifiers or responses are returned. Extract the array of
   returned rows into a temporary snapshot.json.
3. Run `python weekly_planning_bridge.py preview package.json --snapshot snapshot.json`
   and capture the JSON in preview.json. Show the teacher exact conflicts and
   proposed replacements (before/after), block/date counts and blockers. If
   there are conflicts, obtain explicit approval of that exact preview;
   a digest binds the complete approved preview, package, track and dates. It is not authentication. Do not treat initial approval as
   approval to overwrite existing content. If no conflicts, the initial
   approved package suffices. If blocked, stop and resolve; never override.
4. Run `python weekly_planning_bridge.py save preview.json --package package.json --snapshot snapshot.json` (add
   `--approval DIGEST` only after explicit replacement approval). This emits
   one guarded SELECT per changed block. It checks the current classroom mapping, exact draft before-image, published snapshot, dates and started-work locks before invoking the existing restricted
   `tdfc_save_week_plan` RPC with the expected revision and full native draft.
   Execute each query in the same project; do not execute any publication
   function. A null, exception or timeout is not success. After ambiguity,
   re-read before retrying. Never force or bypass a revision conflict.
5. Re-run the snapshot and compare each saved plan with the proposed plan,
   including revision increase. Report saved, unchanged, blocked or
   unconfirmed by block. Never claim all saved if only some succeeded.
6. Open the Plan page and choose the requested week and block. An open clean editor refreshes on the next rerun; use Refresh saved draft if needed. Unsaved edits are retained on revision conflict. Continue
   with the existing independent edit and publish workflow.

This direct path uses existing server functions, not an exposed endpoint.
It can be used by a ChatGPT session with the connector and code execution
available. Without those capabilities use the manual fallback.

## Manual fallback

In the authenticated Plan page select the target instructional week.
Open **Import approved weekly questions**, paste JSON or select a JSON file,
review changes, explicitly authorize any listed replacements, then choose
**Save to editable drafts**. The same validation and preview engine is used.
The importer checks started work with a count-only HEAD request (no student records returned). The ordinary page continues to edit and publish independently. A refresh
without unsaved work is available for externally saved drafts.

## Verification

Run `python -B weekly_planning_bridge_tests.py` with app dependencies in
place. All examples are synthetic. The live connection must be checked
read-only before any approved real transfer. There is intentionally no
synthetic write to a real classroom or publication test against production.

### Offline security and reliability regressions

- `python -B weekly_planning_bridge_tests.py` — package, approval, routing, native grading, CLI and concurrent edits.
- `python -B weekly_planning_bridge_ui_tests.py` — real Streamlit AppTest with an isolated memory store and empty question-bank fixture; paste/file import, authentication, manual edits and stale-session protection.
- `npm install --no-save --ignore-scripts @electric-sql/pglite@0.6.4` then
  `python -B weekly_planning_bridge_pg_tests.py` — real PostgreSQL WASM in memory,
  with synthetic schema and the existing draft-save/snapshot RPC definitions.
  Never execute the test fixture SQL on any real project. This dependency is
  only for optional development testing; it is not a production dependency.

The connected Supabase role remains privileged; the approval digest is a
review integrity check, not a credential or signature. Keep actual packages,
snapshots, previews, SQL and results private. Do not place them in GitHub.

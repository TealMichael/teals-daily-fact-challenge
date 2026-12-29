# Weekly Planning Bridge — schemas 1 and 2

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
unknown fields are rejected. Schema 1 remains unchanged for text-only packages;
schema 2 optionally includes approved diagram bytes (see below). Use only curriculum content. Verify mathematical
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


## Optional diagram attachments (schema 2)

Use schema 2 **only after the matching app release is deployed and verified**.
No new bucket, public endpoint, credentials, table, or column is needed.
Schema 1 continues to work exactly as before. For each question with a diagram,
include its complete native question fields and one additional field:

```json
"image": {
  "data_base64": "<canonical base64 of the local PNG, JPEG, or WebP>",
  "alt": "Describe the graph or diagram without marking the correct choice."
}
```

Use local code to base64-encode the file; never paste encoded image bytes into
chat, terminal output, GitHub or the teacher-visible report. No arbitrary URL,
image path, bank image reference, or student content is accepted. Each source
must be a single static PNG/JPEG/WebP, no greater than 384 KiB and 16 million
pixels. The existing image normalizer produces WebP at up to 1800 pixels.
A normalized image may be at most 128 KiB; the aggregate normalized image
payload per package and per saved block/week may be at most 256 KiB. Schema 2
JSON must be at most 600,000 bytes and the actual guarded SQL at most 1,800,000
bytes. Never bypass the limits; simplify diagrams or split into explicitly
approved targeted transfers, respecting existing pending-byte limits.

The parser computes SHA-256 over the normalized bytes and derives an immutable
date/kind/slot-specific storage path. The local preview stores exact approved
bytes in the private draft's top-level `pending_question_images` manifest and
shows their question references in before/after details. Inspect the actual
normalized WebP bytes from the manifest before authorizing replacements
(e.g. decode the preview's manifest data locally and render each image), and
check every graph label, endpoint, arrow and correct answer. The digest covers
the pending bytes and proposed native question content. Existing images are
protected by the same explicit replacement rules; omitted slots and existing
pending images on other slots remain unchanged. A text-only replacement of an
image question is a conflicting replacement; do not remove its image without
approval.

The direct SQL workflow saves staged diagram bytes with the ordinary guarded
draft save. It does NOT upload binary objects or publish. After the save,
run the ordinary read-only snapshot, then
`python weekly_planning_bridge.py verify preview.json --snapshot saved_snapshot.json`.
Report the pending count separately from completed storage attachment. The
verifier compares complete saved draft contents/revision (including exact
staged bytes) and published snapshots. If the app already processed attachments,
it recognizes the exact manifest-removal revision; this is not a direct Storage
API download by ChatGPT. Never report staged bytes as fully uploaded.

When the teacher next opens the affected block/week in the authenticated Weekly
Planner, it automatically prepares the approved diagrams before showing editing
or publication controls. It validates the saved manifest, classroom, date,
published baseline, started-work lock booleans and draft revision. The existing
private question-images bucket and question_images retention metadata are used
via the Storage API. The upload is non-overwriting and each exact stored WebP,
retention row and signed display URL is verified, then the staged bytes are
removed using the existing revision-guarded draft save. Concurrent edits and
ambiguous saves fail closed and require refresh; retry is explicit, uses the
same immutable object, and cannot overwrite a different object. Failed uploads
leave staged bytes intact, previewable, and cannot be published through the app.
Normal editing, manual uploads, image removal, date-based copies and independent
teacher publication then work as before. When separately saved on-level blocks
both have pending images, open each affected block for its normal review before
using the multi-block publication feature. A pending target cannot silently be
overwritten by a shared publish. Past unprocessed attachments may be explicitly
retired by the teacher; their question text/answers and published assignments
are not changed. Unopened staged drafts retain bounded private bytes until
review, replacement or explicit retirement; successfully processed objects
retain the usual scheduled-date-plus-seven-day expiration.

The existing publication RPC is deliberately unchanged: it operates on saved
native assignment JSON. All supported app publication paths reject a pending
manifest, and the bridge never calls that RPC. Never use schema 2 against a
legacy app release or call publication directly via the connector.

## Manual fallback

In the authenticated Plan page select the target instructional week.
Open **Import approved weekly questions**, paste JSON or select a JSON file,
review changes, explicitly authorize any listed replacements, then choose
**Save to editable drafts**. The same validation and preview engine is used, including diagram previews for
schema 2. Images are automatically prepared when the selected block opens.
The importer checks started work with a count-only HEAD request (no student records returned). The ordinary page continues to edit and publish independently. A refresh
without unsaved work is available for externally saved drafts.

## Verification

Run `python -B weekly_planning_bridge_tests.py` with app dependencies in
place. All examples are synthetic. The live connection must be checked
read-only before any approved real transfer. There is intentionally no
synthetic write to a real classroom or publication test against production.

### Offline security and reliability regressions

- `python -B weekly_planning_bridge_tests.py` — package, approval, routing, native grading, CLI and concurrent edits.
- `python -B weekly_planning_image_bridge_tests.py` — synthetic image validation, routing, approval, exact storage read-back, retention, failure/retry and concurrent edits.
- `python -B weekly_planning_image_bridge_ui_tests.py` — real Streamlit AppTest of auto-processing, failure/retry and manual fallback, using an isolated synthetic Storage double.
- `python -B weekly_planning_bridge_ui_tests.py` — real Streamlit AppTest with an isolated memory store and empty question-bank fixture; paste/file import, authentication, manual edits and stale-session protection.
- `npm install --no-save --ignore-scripts @electric-sql/pglite@0.6.4` then
  `python -B weekly_planning_bridge_pg_tests.py` — real PostgreSQL WASM in memory,
  with synthetic schema and the existing draft-save/snapshot RPC definitions.
  Never execute the test fixture SQL on any real project. This dependency is
  only for optional development testing; it is not a production dependency.

The connected Supabase role remains privileged; the approval digest is a
review integrity check, not a credential or signature. Keep actual packages,
snapshots, previews, SQL and results private. Do not place them in GitHub.

# SPEC - Workspace prototype (Exploration Lab assignment)

Status: design written BEFORE coding. Section 12 is updated at the end with real test names.

## 1. Stack and why

| Part | Choice | Why (beginner-shippable in ~2 days) |
|---|---|---|
| Backend | Python 3.11 + FastAPI + native WebSockets | Preferred stack; one process serves REST and WebSocket. |
| Database | **SQLite in WAL mode, `synchronous=FULL`**, raw `sqlite3` (no ORM) | One file, zero install for a reviewer. `BEGIN IMMEDIATE` gives real all-or-nothing multi-table transactions; a crash mid-transaction rolls back from the WAL. Raw SQL keeps the atomic merge readable. Postgres would be the production choice (row locks, `SELECT ... FOR UPDATE`) but needs an install. |
| Frontend | Next.js 15 + React + TypeScript (client-rendered single-page app, hash routes) | Preferred stack. Plain `fetch` + `WebSocket`, no state library. |
| Editor | Own block editor (one text box per block, stable block ids) | Block ids are what make comments, citations, merges and moves work. A ProseMirror/Tiptap + Yjs binding was judged too risky to get permission-checked and testable in 2 days. |
| Crypto | `cryptography` (Fernet), envelope encryption | Established library. |
| Passwords | `hashlib.scrypt` (stdlib) | No extra dependency, memory-hard. |
| DOCX | `python-docx` | Reads/writes styles, lists, runs (bold/italic), Hindi (UTF-8). |
| PDF | `pypdf` (text extraction), browser native viewer for preview | BSD licence, widely used. |
| Tests | `pytest`, FastAPI `TestClient`, `websockets` for the real-server latency/restart tests | |

Libraries vetted (licence / maturity): fastapi (MIT), uvicorn (BSD), cryptography (Apache-2/BSD), python-docx (MIT), pypdf (BSD), python-multipart (Apache-2), websockets (BSD), pytest (MIT), httpx (BSD), Next.js/React (MIT). `pymupdf` was rejected (AGPL).

## 2. Collaboration method (Task 03): server-authoritative block ops + 3-way text merge, not a CRDT

Considered:
* **Yjs / pycrdt (CRDT).** Converges automatically, but (a) intent is hidden inside CRDT state so the *server-side permission check per change* and "keep both edits visible when they truly clash" are hard to show; (b) pycrdt-websocket is a small beta project; (c) the editor binding (y-prosemirror) plus auth revalidation per message would eat the schedule. Also a CRDT never shows a conflict, but the assignment explicitly allows "check versions and ask users to resolve".
* **Whole-document last-writer-wins.** Rejected: loses work.
* **Chosen: optimistic version check at block level.** A document is an ordered list of **blocks** (paragraph/heading/list item), each with a permanent `block_id`. The client sends an *op* `{op_id, changes:[{block_id, base, new}], retypes, inserts, deletes, moves}`. The server, inside one `BEGIN IMMEDIATE` transaction, for each changed block compares the block's *current* text with the client's `base`:
  * equal -> apply;
  * current == new -> nothing to do;
  * otherwise run **diff3 on words** (`merge3.merge_text`): non-overlapping edits inside one sentence are combined (unless both change the same date, amount or period); overlapping edits become a stored **conflict** (`edit_conflicts`) holding both texts. The block keeps the server text, the other user's text is NOT discarded and shown in a "resolve" box.
  * Different blocks never conflict (Maya editing another clause just works).
* Every accepted op creates one immutable **revision** on the branch (parent = previous head). `Saved` is shown only after the server returns the revision id.
* Idempotency: `(user_id, op_id)` is unique in `idempotency_keys`; a retry returns the stored result and creates nothing. Survives restart (it is in SQLite).
* Offline: the client keeps unsent edits in `localStorage` and replays with the same `op_id`; a paragraph deleted on the client stays deleted when newer server text arrives (`frontend/lib/sync.ts`, `frontend/tests/sync.test.cjs`). Delay/arrival-order tests are possible (arrival order changes which one is "current" and which one becomes the merge/conflict); the tests `test_offline_same_sentence_different_words_merge_in_either_order` and `test_offline_same_words_conflict_keeps_both_texts` run both orders.
* Difference from branch merging: collaboration = many people, same branch, small ops auto-combined or conflict box; merging = two **branches**, three-way against the lowest common ancestor revision, needs review + partner approval.

Order inside one op: changes, restyles, **moves, then inserts**, then deletes, so a new paragraph is placed after its neighbour's new position. The editor sends typing after a 1.2 s pause (3 s at most) and structural changes at once. History is grouped on screen only (one entry per person until they pause); every revision is kept.

**Who is working where:** over the same WebSocket a client sends `{type:"focus", branch_id, block_id|null}`; the server re-checks read access, keeps it in memory only (never stored or audited) and adds `places:[{name,user_id,block_id}]` to the `presence` message.

Limitations (will be repeated in README): block moves are last-writer-wins; two users moving the same block differently keep the later move; no rich-text per-character CRDT.

## 3. Data model (SQLite)

* `firms(id,name)`, `clients(id,firm_id,name)`, `cases(id,firm_id,client_id,name,code)`.
* `users(id,firm_id,username,name,email,password_hash,active)`; `sessions(token_hash,user_id,expires_at,revoked_at)`.
* `memberships(id,user_id,case_id,role{partner|editor|invited_reviewer},granted_at,revoked_at,permission_version)` - **one row per user per case**; revoking sets `revoked_at` and bumps `permission_version`. Firm membership = `users.firm_id`; a case is reachable only if `cases.firm_id == users.firm_id` OR the user is an *invited* external reviewer with a live membership row.
* `invitations(id,case_id,email,role,token_hash,expires_at,used_at,created_by)`; single use = `UPDATE ... WHERE used_at IS NULL AND expires_at>now` and check `rowcount==1`.
* `folders(id,case_id,parent_id,name,deleted_at)`; `files(id,case_id,folder_id,name,kind,archived_at)`; `file_versions(id,file_id,version_no,replaces_version_id,sha256,size,blob_path,mime,uploaded_by,extracted_enc)` - original bytes are stored **encrypted and never modified**; `extracted_enc` = encrypted block list of the extracted text (immutable "source blocks").
* `documents(id,case_id,file_id,title,source_version_id)` = editable draft; `branches(id,document_id,name,created_from_revision_id,created_by,head_revision_id)`.
* `revisions(id,document_id,branch_id,parent_ids_json,author_id,note,kind{edit|save|restore|merge|ai|import},blocks_enc,content_hash,created_at)` - **insert-only** (a trigger rejects UPDATE/DELETE). Full snapshots (simple, O(size) storage, fast reads, trivial immutability) rather than deltas (compact but every read replays history and one corrupt delta breaks all later versions).
* `edit_conflicts(id,document_id,branch_id,block_id,base,current,incoming,author_id,status,resolution_revision_id)`.
* `comments(id,case_id,document_id,branch_id,revision_id,block_id,quote,start,end,author_id,body,state{open|resolved},created_at)` + `comment_events`. Anchor = **stable block id** + quote; location is *derived* against the viewed branch head: block present -> "attached"; block gone -> "location unresolved" (comment kept, shows its saved quote); quote no longer in block -> "text changed - re-check".
* `findings(id,case_id,source_version_id,block_index,start,end,kind,raw_value,norm_value,label)`, `finding_corrections(id,case_id,kind,value,note,author_id,created_at,partner_confirmed_by)`.
* `review_requests(id,document_id,source_branch_id,target_branch_id,state,title,created_by)`, `review_comments`, `merge_previews(id,review_id,base_rev,ours_rev,theirs_rev,merged_blocks_enc,merged_hash,conflicts_json,resolutions_json,created_by,superseded_at)`, `approvals(id,review_id,preview_id,approver_id,target_rev,source_rev,merged_hash,created_at,status{valid|superseded|used},reason)`, `merges(id,review_id,revision_id,approval_id,base_rev,...)`.
* `ai_requests(id,case_id,document_id,branch_id,user_id,input_revision_id,block_id,sel_start,sel_end,sel_text_hash,instruction,context_json,provider,state,attempt,generation_token,outcome,...)`, `ai_proposals(id,request_id,attempt,reply_id UNIQUE,text_enc,state)`, `ai_events`, `case_context(id,case_id,text,source,version,deleted_at)`, `case_ai_services(case_id,provider,allowed)`.
* `idempotency_keys(user_id,key,action,result_json,created_at, PRIMARY KEY(user_id,key))`.
* `audit_log(id,ts,actor_id,case_id,action,target_type,target_id,revision_id,detail_json)` - ids/hashes/lengths only, never document text.

## 4. The single authorization function

`app/authz.py::authorize(conn, user_id, action, case_id=None, resource=None) -> Grant`  - *every* REST route, search, preview, download, WebSocket message and background/AI apply calls it; there is no other place where role or membership is read.

Steps (fresh DB read each call, nothing cached): user active -> case exists -> case in user's firm or live external membership -> membership row with `revoked_at IS NULL` -> role allowed for `action` in `ROLE_ACTIONS` -> for document resources the doc really belongs to that case. A failure to see the case raises `NotFound` (HTTP 404, identical body for "does not exist" and "not allowed", so IDs/filenames do not leak); a member whose role does not allow the action, or who has been removed, gets 403. `resolve_case(resource_type,id)` maps document/file/branch/review/comment/ai-request ids to their case first, so callers cannot pass a case they are allowed in with a document from another.

Role matrix: partner = everything incl. approve, merge, manage members, invite. editor = read, edit, comment, branch, request review, resolve conflicts, merge an *approved* review, upload. invited_reviewer = read, comment, request changes on reviews; no edit/branch/approve/merge/upload. Approve requires partner + live membership **at approval time and again at merge time**.

Search: SQL restricted to case ids from the user's live memberships (`allowed_case_ids()`), so nothing outside them is read.
WebSocket: token in first message (never in URL), each message calls `authorize`; each *outbound* broadcast is filtered by `authorize` for the receiver; on removal the server pushes `access_revoked` and stops sending that case's branches; on a role change it pushes `role_changed`; on logout or session expiry it closes the connection and sends no further text. Old session token cannot help: sessions only prove identity; permission is the membership row.

## 5. Merge engine (Task 04)

* Revisions form a DAG (`parent_ids_json`; merge revisions have 2 parents).
* `revisions.best_common_ancestor(a,b)`: common ancestors minus any that is an ancestor of another common ancestor. Exactly one -> base. Zero or several -> **stop with explanation** (no guessing).
* `merge3.merge_documents(base,ours,theirs)`: per block id: unchanged on one side -> take the other; changed identically -> take it; both changed -> word-level `merge_text`; clash or edit-vs-delete -> conflict. Order starts from the target's, and paragraphs the source added or moved are placed after the same neighbour; if both moved one paragraph to different places, the target position wins with a visible warning. A move on one side with a deletion on the other is a conflict.
* A **preview** stores `(base_rev, ours_rev, theirs_rev, merged_blocks, conflicts, resolutions)` and `merged_hash = sha256(canonical merged blocks)`. Resolutions need a **reason**.
* **Approval** (`approvals`) binds `(target_rev, source_rev, merged_hash)`. Merge re-derives everything inside the transaction: heads equal the approved revs, recomputed merged text hash equals approved hash, approver is still a partner with live access, no unresolved conflicts, review state is `Approved`, the approval is `valid`. Else HTTP 409 with the reason. Approvals are marked `superseded` (and kept in history) at the moment a branch changes, a new preview is made or changes are requested.
* **Atomic merge**: one `BEGIN IMMEDIATE` writes merged revision + moves branch head + `merges` row + approval `used` + review `Merged` + audit row; any failure -> ROLLBACK. Failure injection hook `MERGE_FAILPOINT` (env/ test arg) lets tests raise or `os._exit` mid-transaction and prove the previous state is intact after restart. Required DB config: `PRAGMA journal_mode=WAL; synchronous=FULL; foreign_keys=ON; busy_timeout`, set in `db.connect()`.
* Idempotent: repeating approve returns the same valid approval; repeating merge returns the existing merge (`merges.review_id` is UNIQUE). No client key is needed (an `Idempotency-Key` header is accepted but not used).
* Review states: Draft -> In Review -> (Changes Requested <-> In Review) -> Approved -> Merged. Any new revision on either branch (or preview change) moves Approved -> In Review and marks the approval `superseded`.
* Restore = new revision (copy of old blocks, kind `restore`) after current head; nothing mutated.

## 6. Evidence, review table and sources (Task 02)

* Importing a file creates `file_versions` row (encrypted original + immutable extracted blocks). Uploading a later file as a new version of the same file (`replaces_version_id`) never touches v1.
* Findings are extracted per *source version* by `findings.extract_from_blocks` (regex on sentences, generic). A finding stores `source_version_id, block_index, start, end` (sentence offsets) so the link always opens **that** version. If the version is not the latest, or the file is archived -> badge **"Older version"** (the link still opens); if the stored file or its extract cannot be opened -> **"Source unavailable"**.
* `build_review_table(case)` groups by kind: different values, or a value against "not agreed" -> "Different values - needs review"; same value but stated in one source and only proposed in another -> needs review; nothing agreed or found -> **Unknown** (never `0 days`); otherwise "Same value in all sources" or "Single source". Corrections are separate rows labelled "Lawyer correction (not approved)"; a partner can add "Partner confirmed". Each value shows supplier (document+version or person) and approval status.
* Comments: see data model. Moves keep `block_id` so anchors follow. Delete -> unresolved, comment kept.

## 7. Files (Task 01)

Allowed: `.docx`, `.pdf` (extension + magic bytes + for docx a zip-structure check), max `MAX_UPLOAD_BYTES` (default 10 MB). Stored as `uuid.bin` under `data/blobs`, encrypted with the **case data key** (Fernet) which is itself wrapped with the master key from `APP_MASTER_KEY` (env) or an auto-generated `data/master.key` (dev only). Download/preview decrypts only after `authorize`. Responses: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`. Limit: SQLite itself is not encrypted (revision text is, comments/findings are not) - documented. Removing access cannot erase what a user already downloaded.

## 8. AI (Task 05)

State machine `queued -> running -> waiting_for_review -> completed` plus `failed` and `cancelled`; `outcome` of completed = accepted | rejected | stale. A reply for someone who lost access leaves the request `failed` (blocked). Each (re)try increments `attempt` and issues a new `generation_token`; every reply carries `(request_id, attempt, generation_token, reply_id)`.
Provider = `demo` (prepared replies; behaviour switch = names from `ai_cases.json` only decides *when/how often the fake provider delivers*); all checks live in `ai.handle_provider_reply` / `ai.accept` and are generic:
1. reply must match current attempt+token and a request in `queued` or `running`; else ignored and logged (`cancelled`, `old attempt`);
2. duplicate `reply_id` ignored;
3. requester still authorized (`authorize(...,'edit')`), else request fails and proposal text is dropped;
4. on accept: the selected words must still be present exactly once, and the sentence they were selected from (read from the request's input revision) must be unchanged; else `stale` (offer a fresh request on the current text). Edits to other sentences do not block it.
5. context snapshot (ids+versions of `case_context` items used) must equal the live ones; else flagged "context changed", accept blocked until regenerated;
6. accept runs through `collab.apply_op` (same permission, version and merge rules as a human edit) with op_id `ai:<proposal_id>` (idempotent); undo = new op restoring the old text only if the block still has the accepted text.
Services: `case_ai_services` allow-list; default only `demo`. Only the selection, instruction and that case's own context items ever go to a provider; logs hold ids only.

## 9. Security / logging

Passwords scrypt; session tokens random 256-bit, only SHA-256 stored; login rate limiting by (username) counter; CORS limited to localhost origins; uploads validated; no secrets in repo (`.env.example` only). Log lines hold ids/status only (test asserts no document text in captured logs). Audit rows are per action with actor, case, revision.

## 10. Research sources consulted
* Yjs docs https://docs.yjs.dev/ ; pycrdt-websocket (PyPI/GitHub, small beta project, depends on pinned pycrdt range) - reason for not choosing CRDT.
* Khanna, Kunal, Pierce, "A Formal Investigation of Diff3", FSTTCS 2007 - the algorithm family behind `merge3`; note from the paper: separate edits can still conflict when adjacent, which matches our behaviour (adjacent word edits conflict).
* Git book "Branching and Merging" (optional reading in pack) - LCA/merge base, merge commits with two parents.
* SQLite docs: WAL (https://www.sqlite.org/wal.html), atomic commit, isolation (`BEGIN IMMEDIATE`); `synchronous=FULL` needed for per-commit durability in WAL.
* `cryptography` Fernet docs + envelope-encryption pattern (data key wrapped by master key; bind wrapped key to its record - we store one wrapped key per case row).
* FastAPI WebSocket docs (no per-connection auth after connect -> we re-check per message).

## 11. Brainstorm answers (short)
The ten required answers are handwritten and submitted separately; the task-page questions: Task1 authorize()/memberships table (alternative: ACL per document, rejected - more rows, easier to forget a check) / revoke = `revoked_at` read on every call + socket close / downloads cannot be recalled. Task2 block_id + branch_id + source_version_id; comments by block id (alternative: character offsets, break on edits); formatting preserved = headings, bullet/number lists, bold, italic, Hindi; not preserved: fonts, tables, images, tracked changes (shown in a banner). Task3 3-way merge, conflict box when overlapping. Task4 revisions DAG + approvals bound to hashes. Task5 states + generation token.

## 12. Test map
Every rule has a named test in `backend/tests/` (154 tests; `python run.py test`). Main ones:

| Rule | Test |
|---|---|
| Other firm/case cannot read, preview, download, search | `test_blocked_reads_by_id_preview_text_download_search`, `test_search_finds_only_permitted_cases` |
| One authorize function, revoked is read fresh | `test_authorize_function_matrix`, `test_remove_member_blocks_old_login_everywhere` |
| Files encrypted, originals unchanged | `test_files_are_encrypted_at_rest_and_originals_unchanged`, `test_original_upload_bytes_unchanged_after_edit_and_export` |
| Review table, v2, correction rows | `test_review_table_conflicting_values_and_unknown_notice`, `test_v2_value_and_correction_both_4m_are_shown_as_separate_rows`, `test_reference_check_after_v2` |
| Comment follows paragraph / deleted paragraph | `test_comment_resolve_reopen_and_anchor_follows_move`, `test_move_clause_and_delete_commented_paragraph` |
| Offline merge / conflict kept | `test_offline_same_sentence_different_words_merge_in_either_order`, `test_offline_same_words_conflict_keeps_both_texts` |
| Retry applies once, survives restart | `test_lost_saved_reply_retry_creates_one_revision`, `test_confirmed_edit_survives_restart_and_retry_after_restart_is_deduplicated` |
| Access removed: edit not saved, socket cut | `test_access_removed_while_offline_pending_edit_not_saved`, `test_open_tab_is_cut_off_live_when_access_removed` |
| Merge atomic, crash safe | `test_merge_failure_inside_transaction_rolls_everything_back`, `test_process_crash_mid_merge_leaves_intact_state_then_merge_works` |
| Approval bound to content | `test_full_review_flow_old_approval_rejected_after_branch_change`, `test_wording_changes_but_neither_branch_changes_blocks_old_approval` |
| Second merge base | `test_second_merge_finds_new_shared_start_and_does_not_reapply`, `test_no_clean_base_stops_with_explanation` |
| AI late / duplicate / cancel+retry / stale | `test_delayed_reply_after_user_edit_does_not_overwrite_and_fresh_proposal_works`, `test_duplicate_reply_delivered_twice_stored_once`, `test_old_attempt_reply_after_cancel_and_retry_is_not_the_new_reply`, `test_context_removed_makes_change_visible_and_blocks_silent_apply` |
| No document text in logs | `test_logs_and_audit_hold_no_document_text` |
| Resolving a conflict never drops a later edit | `test_resolving_a_conflict_never_silently_drops_a_later_edit`, `test_resolving_conflict_on_the_same_paragraph_that_changed_clashing_is_refused` |
| Revision comparison | `test_compare_two_revisions_shows_word_changes_added_removed_and_is_case_scoped` |
| Open comments recorded with a conflict decision | `test_open_comments_on_a_conflicting_clause_are_shown_and_recorded_with_the_resolution` |
| Review state rules | `test_cannot_approve_a_draft_and_reapproval_after_changes_requested_is_clean` |
| Bad input is a 400, not a crash | `test_bad_input_gives_400_not_a_server_error` |
| Bad paragraph is named and others still save | `test_rejected_edit_names_the_paragraph_and_other_paragraphs_still_save` (+ `frontend/tests/markup.test.cjs`) |
| Value vs "not agreed" / only proposed needs review | `test_30_days_against_not_agreed_needs_review`, `test_stated_value_against_only_proposed_value_needs_review` |
| Logout / expiry stop live updates; role change reaches open tabs | `test_logout_closes_the_live_connection`, `test_expired_session_gets_no_pushed_text`, `test_role_change_is_pushed_to_open_tabs` |
| History kind and note chosen by the server | `test_client_cannot_choose_revision_kind_or_note` |
| Merge base stays fast; malformed requests get 400 | `test_shared_start_is_found_quickly_after_hundreds_of_saves`, `test_malformed_ops_are_rejected_with_400` |
| Whole connected check, real server | `test_connected_check_end_to_end` |

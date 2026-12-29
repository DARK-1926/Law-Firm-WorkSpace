# Legal Document Workspace - local prototype (Exploration Lab assignment)

One application, one URL, all five tasks plus the "connected check":
private firm/case workspace, source-linked review table, real-time editor, branches with review and merge, and AI suggestions
(demo mode, prepared replies). Design reasons are in [SPEC.md](SPEC.md).

## Screenshots

Taken from the demo, with test users and sample documents only.

### Case documents, in folders

![Case documents, in folders](docs/screenshots/documents.jpg)

### Review table: each value opens the exact sentence in its source file

![Review table: each value opens the exact sentence in its source file](docs/screenshots/review-table.jpg)

### Two people editing the same draft, with comments

![Two people editing the same draft, with comments](docs/screenshots/editor-comments.jpg)

### Access removed while offline: the unsent words are refused but shown to the person

![Access removed while offline: the unsent words are refused but shown to the person](docs/screenshots/access-removed.jpg)

### Merge conflict: a person chooses and gives a reason

![Merge conflict: a person chooses and gives a reason](docs/screenshots/merge-conflict.jpg)

### Merged after partner approval, with the decision and approval history

![Merged after partner approval, with the decision and approval history](docs/screenshots/merged.jpg)

### A late AI reply for text that has since changed is not applied

![A late AI reply for text that has since changed is not applied](docs/screenshots/ai-out-of-date.jpg)

### AI rewrite with the optional Google Gemini choice: nothing changes until Accept

![AI rewrite with the optional Google Gemini choice: nothing changes until Accept](docs/screenshots/ai-gemini.jpg)

## 1. Requirements

| Needed | Version tested | Notes |
|---|---|---|
| OS | Windows 11 (also written to work on macOS/Linux) | |
| Python | 3.11 (3.11+ should work) | `python --version` |
| Node.js + npm | Node 20 or newer | only to build the UI once |
| Disk | about 700 MB (mostly `node_modules`) | |
| Internet | only during install | the app calls no outside service unless you turn on the optional Gemini choice (section 6) |

No database server, no Docker, no model download, no paid API key, no personal account.

## 2. Install, seed, start (from this folder)

```powershell
python run.py setup     # creates backend/.venv, installs Python and Node packages, builds the UI, seeds the database
python run.py start     # starts the app
```

Then open **http://localhost:8000** (one port: the backend also serves the built UI).

Other commands:

```powershell
python run.py seed      # RESET to the starting users, permissions, documents (run before each demo/test scenario)
python run.py test      # all automated tests (about 3 minutes)
python run.py zip       # build the clean submission ZIP into dist/
```

`run.py` is only a thin wrapper. The raw commands are:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -X utf8 -m app.seed --reset
.venv\Scripts\python -m uvicorn app.main:app --port 8000 --no-access-log
.venv\Scripts\python -m pytest -q
cd ..\frontend
npm install
npm run build              # writes frontend/out which the backend serves
```

Keeping installs on another drive: set `PIP_CACHE_DIR` and `npm_config_cache` to a folder on that drive before `setup`.

## 3. Database and the starting data

SQLite file `backend/data/workspace.db` (created automatically; WAL mode, `synchronous=FULL`, foreign keys on).
Encrypted file blobs are in `backend/data/blobs/`. `python run.py seed` deletes both and rebuilds them from `sample_data/`
(the supplied documents; their SHA-256 hashes are checked against `source_manifest.json` first).

Starting state: firms *Mehta & Rao Legal* and *Iyer & Menon*; cases *Sahyadri acquisition*, *Restricted review* (client Aravali Research) and *Separate supplier matter* (client Malabar Trading);
folders, uploaded sources 01-06, 08, 09 (07 is kept back to test later uploads), editable drafts of the first
agreement and the client note, and two AI case-context items.

## 4. Local test accounts (demo only - not real passwords)

| Username | Password | Who |
|---|---|---|
| maya | `Demo-Maya-2027!` | Partner, Mehta & Rao (Sahyadri + Aravali) |
| arjun | `Demo-Arjun-2027!` | Editor, Mehta & Rao (Sahyadri + Aravali) |
| nisha | `Demo-Nisha-2027!` | Editor, Mehta & Rao (Sahyadri only) |
| kabir | `Demo-Kabir-2027!` | Invited reviewer (Sahyadri only; comments, may request changes; cannot edit or merge) |
| leena | `Demo-Leena-2027!` | Partner, Iyer & Menon (Malabar only; must not see Sahyadri) |

The login page also has one-click "Quick sign-in (test users)" buttons. The login token is kept in `sessionStorage`,
so **two browser tabs can be two different users** (handy for the live demo).

## 5. Configuration

`.env.example` lists every setting; all have safe defaults and **`.env` is optional**. The only secret you might add is your own Gemini key (section 6); `.env` is left out of the ZIP and must not be committed.
With no `APP_MASTER_KEY` a throw-away dev key file is created in `backend/data/` (excluded from the ZIP).

## 6. Demo mode for AI

Demo mode is the default: no model or key is used. `backend/app/demo_ai_replies.json` plus phrase rules produce replies for any selected text.
The demo modes (normal, delayed, duplicate, cancelled, old reply after retry, access removed, context removed, failed) only control *when and how often*
the fake provider delivers, so the late and duplicate-reply behaviour can be shown on any paragraph.
(A *lost* "Saved" reply is an editing case, covered in Task 3 tests, not an AI mode.)
When a reply is held, the AI tab shows a "Deliver it now" button (`POST /api/ai/{id}/demo-deliver`).
A case-level allow-list (`case_ai_services`) means only the `demo` service is allowed by default.

**Optional real model (Google Gemini).** Put `GEMINI_API_KEY=...` in `.env` (your own key; `GEMINI_MODEL` defaults to
`gemini-3.6-flash`, falling back to `gemini-3.5-flash` when busy), restart, then as a partner open the case, *AI context* tab, and allow Google Gemini. The AI tab then
offers it. What is sent to Google: the selected text, your instruction and that case's instructions, nothing else.
Permission and the case's setting are checked before sending and again when the reply arrives; a cancelled, retried or
edited-over request is not applied, as in demo mode. The key is read from the environment and never stored or logged.

## 7. Tests and checks

`python run.py test` = `pytest` in `backend/` (154 tests, all passing, about 3 minutes; `npm test` in `frontend/` runs 26 more). Each test starts from a copy of a
freshly seeded database, so tests do not depend on each other.

| File | Covers |
|---|---|
| `test_task1_workspace.py` | firm/case isolation (read, id guess, preview, download, search), roles, invitations, revocation, encryption, upload checks |
| `test_task2_editor.py` | DOCX/PDF import and export, review table, source links, v2 handling, lawyer corrections, comments |
| `test_task3_realtime.py` | sync, presence, offline merge/conflict, retry de-duplication, access removal, socket cut-off |
| `test_task4_merge.py` | immutable revisions, 3-way merge, conflicts, open comments on conflicts, revision comparison, review states, approval binding, second merge, crash/rollback |
| `test_places_and_moves.py` | who is working in which paragraph (and that it goes when access is removed); a new paragraph follows a moved neighbour |
| `test_task5_ai.py` | request states, late/duplicate/stale replies, cancel+retry, permission and context checks, no text in logs |
| `test_review_safety.py` | what a merge changes (deleted and combined clauses), open conflicts block approval, cancelled invitations, selections that move, change notes, uploads in the review table, Word lists and links |
| `test_regressions.py`, `test_activity_names.py` | earlier fixed bugs; activity-log names |
| `test_live_restart_and_latency.py` | real server process: restart after a saved edit, retry de-duplication, edit-to-other-user latency |
| `test_connected_check.py` | the whole 5-step connected check against a real server, including a server killed mid-merge |

Frontend checks: `cd frontend && npm test && npx tsc --noEmit && npm run build` (`npm test` covers the bold/italic markup and cursor rules, and the rules that stop another person's save from undoing your unsent typing or deletions). To use another port, set `APP_PORT` before `python run.py start`.

**Timing measured** (real server + real WebSocket, 2 users, 15 edits, same laptop): edit-to-other-user median 38.7 ms,
95th percentile about 43 ms. This is send-to-receive on the server path; the editor also waits for a 1.2 s pause in typing (at most 3 s) before sending, so on screen the other person sees a change after roughly 1.2 to 3 s; adding, moving and deleting paragraphs are sent at once. Local only; no network or large-document figures were measured.

## 8. The connected check by hand (UI)

1. `python run.py seed`, `python run.py start`. Tab A: sign in as **arjun**; tab B: **nisha**. Both open *Sahyadri acquisition > Documents >
   01_acquisition_agreement_v1.docx > Open editor*. Type in one tab; the other updates; the pill shows "Saving..." then "Saved" only after the server confirms; presence chips show who is online, and the paragraph each other person is working in is outlined with their name (click their name at the top to go there). Drag the handle left of a paragraph to move it. In *History*, one person's typing is one entry until they pause (10 s to 10 min, your choice); every save is still kept inside it.
   Sign in as **leena**: Sahyadri is not listed, and its ids return "not found".
2. Editor > "History" tab > "Branch from here" (make two branches), then change the same clause differently on each (switch branches with the chips at the top). Sign in as **kabir** and comment on a sentence (the comment keeps its block and source position).
3. *Reviews* tab: create a review (source branch into target branch), "Submit for review", "Prepare merge preview". The preview lists what merging would change in the target (deleted, changed and added clauses, with open comments) and any sentence combined from both drafts. Resolve each conflict (a reason is required), sign in as **maya**, approve. Then edit one branch: the preview and the approval are withdrawn (a yellow note says why, "Merge now" disappears and the old approval shows as superseded). Prepare a fresh preview, choose again if the clashing wording changed, approve again, merge. An unresolved editing conflict on either branch also blocks approval. (Editor > History: "Save version" stores a change note; "Compare with latest" shows a word-level comparison.)
4. Editor > select a phrase > "Rewrite" > "AI rewrite" tab: choose **Delayed reply**, "Ask AI to rewrite", edit that sentence meanwhile, "Deliver it now": the proposal is shown with "out of date, NOT applied", and Accept is refused so your edit stays.
   Nisha: press "Go offline (demo)", type, then as maya remove nisha from *Team*; Nisha goes online and sees "Your unsent text was NOT saved", with her text shown for copying.
5. Stop the server (Ctrl+C) and start it again: history, comments and approvals are all there.

The same sequence runs automatically in `backend/tests/test_connected_check.py`.

## 9. Libraries reused (all vetted for licence and upkeep before use)

Backend: FastAPI 0.168.4 (MIT), uvicorn 0.58.0 (BSD), cryptography 51.0.1 (Apache-2/BSD), python-docx 1.2.0 (MIT),
pypdf 7.4.2 (BSD-3), python-multipart 0.0.37 (Apache-2), websockets 17.4 (BSD-3); tests: pytest 9.2.0 (MIT), httpx 0.29.0 (BSD-3).
Frontend: Next.js 15.5.9 (MIT), React 19.1.0 (MIT), TypeScript 5.7.2 (Apache-2). The interface font Schibsted Grotesk (SIL OFL 1.1) is bundled,
and one card effect is adapted from React Bits (MIT with Commons Clause); full notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Rejected: PyMuPDF (AGPL), CRDT libraries (see SPEC.md section 2). Passwords use Python's built-in `hashlib.scrypt`.
The word-level three-way text merge (diff3 idea) is my own code in `backend/app/merge3.py`, built on Python's `difflib`.

## 10. AI help used

I used Claude (Anthropic) via Claude Code to plan, write and test most of this code, and to research the design options
listed in SPEC.md section 10. Claude also ran the tests and the browser checks (the author should re-run them). Server behaviour described here is covered by the backend tests; screen behaviour was checked by hand in a browser.
At run time the app uses the demo provider by default; Google Gemini is optional (section 6).

## 11. Unfinished work and honest limits

* **AI is one rewrite action.** The real-model option has automated tests with a stand-in for the network call; it has no streaming, rate limiting or cost control. The demo provider gives prepared replies only.
* **Live edits that change the same date, amount or period are a conflict** when the value is written in the usual English, numeric or Hindi month forms, so it is not silently combined. Other wording changes in one sentence are still combined, with a message asking you to read it.
* **Not a character-level CRDT.** Edits merge per paragraph with a word-level three-way merge. Edits to adjacent words, or the same words, produce a visible conflict box where a person chooses.
  Moving a paragraph or changing its style is last-writer-wins.
* **Not built:** a rich-text editor (see next point). Invitations are a pasted token (accepted on the *Your cases* page), or a link you copy and send yourself. Nothing is e-mailed and there is no sign-up page: the person must already have an account.
* **Value extraction is pattern-based:** common English date forms, INR / Rs. / ₹ amounts (including lakh, crore, million) and notice periods worded as notice. Other wording, other currencies and Hindi amounts are not found, so read the sources.
* **Rich text is limited** to headings, bullets, numbering, bold, italic (and Hindi text). Tables, images, fonts and tracked changes are not imported; a warning says so.
  The editor is a plain text box per paragraph, so bold/italic show as `<b>`/`<i>` tags while editing.
* **Lists:** indented (nested) levels from Word are shown as one level (a warning says so). In the editor and in exports, numbering restarts after a heading, not at every new list.
* **Kabir's access is case-level**, not limited to one document.
* **SQLite itself is not encrypted.** File blobs, revision text, source extracts and AI proposal text are encrypted with per-case keys; comments, review comments, findings, AI instructions, AI case instructions, feedback and names are not.
  The master key defaults to a dev key file for the demo. A real deployment would put it in a key manager.
* A downloaded copy of a file cannot be recalled after access is removed.
* Frontend testing was manual (browser) plus type check, build and a small `npm test` for the markup and sync rules; there are no automated UI tests.
* AI accept checks that the **sentence you selected from** is still there unchanged (and permissions and case context); an edit to a different sentence does not block it. AI requests are visible to every editor of the case, not only the person who asked.
* The demo AI only rephrases a few legal phrases (use the liability sentence to see a change); other text comes back nearly unchanged.
* The merge-failure test uses a failpoint environment variable (`MERGE_FAILPOINT`); real disk-full or power-loss was not simulated.
* `main.py` uses FastAPI `on_event` start-up hooks, which print a deprecation warning only.
* Only tested on Windows 11 and Python 3.11. Not hosted; not load-tested.

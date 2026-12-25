CREATE TABLE firms(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE clients(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id), name TEXT NOT NULL);
CREATE TABLE cases(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id),
  client_id TEXT NOT NULL REFERENCES clients(id), name TEXT NOT NULL, code TEXT NOT NULL);
CREATE TABLE users(id TEXT PRIMARY KEY, firm_id TEXT NOT NULL REFERENCES firms(id), username TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL, email TEXT NOT NULL, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
  expires_at REAL NOT NULL, revoked_at REAL);
CREATE TABLE memberships(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id),
  case_id TEXT NOT NULL REFERENCES cases(id), role TEXT NOT NULL CHECK(role IN('partner','editor','invited_reviewer')),
  granted_at REAL NOT NULL, revoked_at REAL, permission_version INTEGER NOT NULL DEFAULT 1,
  UNIQUE(user_id, case_id));
CREATE TABLE invitations(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), email TEXT NOT NULL,
  role TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL, expires_at REAL NOT NULL, used_at REAL,
  created_by TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE login_attempts(username TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE case_keys(case_id TEXT PRIMARY KEY REFERENCES cases(id), wrapped_key BLOB NOT NULL);

CREATE TABLE folders(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), parent_id TEXT REFERENCES folders(id),
  name TEXT NOT NULL, deleted_at REAL);
CREATE TABLE files(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), folder_id TEXT REFERENCES folders(id),
  name TEXT NOT NULL, source_key TEXT, review_source INTEGER NOT NULL DEFAULT 0, archived_at REAL);
CREATE TABLE file_versions(id TEXT PRIMARY KEY, file_id TEXT NOT NULL REFERENCES files(id), version_no INTEGER NOT NULL,
  replaces_version_id TEXT, sha256 TEXT NOT NULL, size INTEGER NOT NULL, blob_name TEXT NOT NULL, mime TEXT NOT NULL,
  original_name TEXT NOT NULL, uploaded_by TEXT NOT NULL, uploaded_at REAL NOT NULL, extracted_enc BLOB NOT NULL,
  UNIQUE(file_id, version_no));

CREATE TABLE documents(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), file_id TEXT REFERENCES files(id),
  title TEXT NOT NULL, source_version_id TEXT, created_by TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE branches(id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id), name TEXT NOT NULL,
  created_from_revision_id TEXT, created_by TEXT NOT NULL, created_at REAL NOT NULL, head_revision_id TEXT,
  UNIQUE(document_id, name));
CREATE TABLE revisions(id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES documents(id),
  branch_id TEXT NOT NULL REFERENCES branches(id), parent_ids TEXT NOT NULL, seq INTEGER NOT NULL,
  author_id TEXT NOT NULL, note TEXT NOT NULL, kind TEXT NOT NULL, blocks_enc BLOB NOT NULL,
  content_hash TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TRIGGER revisions_no_update BEFORE UPDATE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TRIGGER revisions_no_delete BEFORE DELETE ON revisions BEGIN SELECT RAISE(ABORT,'revisions are immutable'); END;
CREATE TABLE edit_conflicts(id TEXT PRIMARY KEY, document_id TEXT NOT NULL, branch_id TEXT NOT NULL, block_id TEXT NOT NULL,
  base_enc BLOB, current_enc BLOB, incoming_enc BLOB, author_id TEXT NOT NULL, kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL, resolved_by TEXT, resolved_revision_id TEXT);
CREATE TABLE idempotency_keys(user_id TEXT NOT NULL, key TEXT NOT NULL, action TEXT NOT NULL, result_json TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY(user_id, key));

CREATE TABLE comments(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL, branch_id TEXT NOT NULL,
  revision_id TEXT NOT NULL, block_id TEXT NOT NULL, quote TEXT NOT NULL, start INTEGER, "end" INTEGER,
  author_id TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open', created_at REAL NOT NULL);
CREATE TABLE comment_events(id INTEGER PRIMARY KEY AUTOINCREMENT, comment_id TEXT NOT NULL, actor_id TEXT NOT NULL,
  event TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE findings(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, source_version_id TEXT NOT NULL, block_index INTEGER NOT NULL,
  start INTEGER NOT NULL, "end" INTEGER NOT NULL, kind TEXT NOT NULL, raw_value TEXT, norm_value TEXT, label TEXT NOT NULL,
  sentence TEXT NOT NULL);
CREATE TABLE finding_corrections(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
  note TEXT NOT NULL, author_id TEXT NOT NULL, created_at REAL NOT NULL, partner_confirmed_by TEXT, confirmed_at REAL);

CREATE TABLE review_requests(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL,
  source_branch_id TEXT NOT NULL, target_branch_id TEXT NOT NULL, title TEXT NOT NULL, state TEXT NOT NULL,
  created_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE review_comments(id INTEGER PRIMARY KEY AUTOINCREMENT, review_id TEXT NOT NULL, author_id TEXT NOT NULL,
  kind TEXT NOT NULL, body TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE merge_previews(id TEXT PRIMARY KEY, review_id TEXT NOT NULL, base_rev TEXT NOT NULL, ours_rev TEXT NOT NULL,
  theirs_rev TEXT NOT NULL, merged_enc BLOB NOT NULL, merged_hash TEXT NOT NULL, conflicts_enc BLOB NOT NULL,
  resolutions_enc BLOB NOT NULL, warnings TEXT NOT NULL, created_by TEXT NOT NULL, created_at REAL NOT NULL, superseded_at REAL);
CREATE TABLE approvals(id TEXT PRIMARY KEY, review_id TEXT NOT NULL, preview_id TEXT NOT NULL, approver_id TEXT NOT NULL,
  target_rev TEXT NOT NULL, source_rev TEXT NOT NULL, base_rev TEXT NOT NULL, merged_hash TEXT NOT NULL, created_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'valid', reason TEXT);
CREATE UNIQUE INDEX approvals_one_live ON approvals(review_id, preview_id, approver_id) WHERE status='valid';
CREATE TABLE merges(id TEXT PRIMARY KEY, review_id TEXT NOT NULL UNIQUE, revision_id TEXT NOT NULL, approval_id TEXT NOT NULL,
  base_rev TEXT NOT NULL, target_rev TEXT NOT NULL, source_rev TEXT NOT NULL, merged_by TEXT NOT NULL, created_at REAL NOT NULL);

CREATE TABLE case_context(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1, created_by TEXT NOT NULL, deleted_at REAL);
CREATE TABLE case_ai_services(case_id TEXT NOT NULL, provider TEXT NOT NULL, allowed INTEGER NOT NULL, PRIMARY KEY(case_id, provider));
CREATE TABLE ai_requests(id TEXT PRIMARY KEY, case_id TEXT NOT NULL, document_id TEXT NOT NULL, branch_id TEXT NOT NULL,
  user_id TEXT NOT NULL, input_revision_id TEXT NOT NULL, block_id TEXT NOT NULL, sel_start INTEGER NOT NULL, sel_end INTEGER NOT NULL,
  sel_hash TEXT NOT NULL, sel_text_enc BLOB NOT NULL, instruction TEXT NOT NULL, context_json TEXT NOT NULL, provider TEXT NOT NULL,
  demo_mode TEXT, state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1, generation_token TEXT NOT NULL, outcome TEXT,
  progress INTEGER NOT NULL DEFAULT 0, message TEXT, feedback TEXT, parent_request_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE ai_proposals(id TEXT PRIMARY KEY, request_id TEXT NOT NULL, attempt INTEGER NOT NULL, reply_id TEXT NOT NULL UNIQUE,
  text_enc BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'pending', accepted_revision_id TEXT, undo_revision_id TEXT,
  old_text_enc BLOB, created_at REAL NOT NULL);
CREATE TABLE ai_pending_replies(id TEXT PRIMARY KEY, request_id TEXT NOT NULL, attempt INTEGER NOT NULL,
  generation_token TEXT NOT NULL, reply_id TEXT NOT NULL, kind TEXT NOT NULL, text_enc BLOB, held INTEGER NOT NULL DEFAULT 1,
  delivered_at REAL);
CREATE TABLE ai_events(id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT NOT NULL, ts REAL NOT NULL, event TEXT NOT NULL);
CREATE TABLE audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor_id TEXT, case_id TEXT, action TEXT NOT NULL,
  target_type TEXT, target_id TEXT, revision_id TEXT, detail TEXT);
CREATE INDEX idx_rev_branch ON revisions(branch_id, seq);
CREATE INDEX idx_audit_case ON audit_log(case_id, id);

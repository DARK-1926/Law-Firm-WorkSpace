-- Run at first setup and again at every start, so a database made before tasks existed gets the table too.
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
  title_enc BLOB NOT NULL, assignee_id TEXT NOT NULL REFERENCES users(id), due_date TEXT,
  branch_id TEXT REFERENCES branches(id), created_by TEXT NOT NULL, created_at REAL NOT NULL,
  done_at REAL, done_by TEXT);
CREATE INDEX IF NOT EXISTS tasks_by_case ON tasks(case_id);
-- Who a comment or reply named, and which of those items each person has already dealt with.
CREATE TABLE IF NOT EXISTS comment_mentions(comment_id TEXT NOT NULL REFERENCES comments(id), user_id TEXT NOT NULL REFERENCES users(id),
  PRIMARY KEY(comment_id, user_id));
CREATE TABLE IF NOT EXISTS comment_seen(comment_id TEXT NOT NULL REFERENCES comments(id), user_id TEXT NOT NULL REFERENCES users(id),
  PRIMARY KEY(comment_id, user_id));
-- Clients: people outside the case team who can only answer the questions sent to them. They are NOT memberships.
CREATE TABLE IF NOT EXISTS client_access(user_id TEXT NOT NULL REFERENCES users(id), case_id TEXT NOT NULL REFERENCES cases(id),
  granted_at REAL NOT NULL, revoked_at REAL, PRIMARY KEY(user_id, case_id));
CREATE TABLE IF NOT EXISTS client_questions(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), document_id TEXT NOT NULL REFERENCES documents(id),
  branch_id TEXT NOT NULL REFERENCES branches(id), block_id TEXT NOT NULL, revision_id TEXT NOT NULL REFERENCES revisions(id),
  client_id TEXT NOT NULL REFERENCES users(id), question_enc BLOB NOT NULL, wording_enc BLOB NOT NULL,
  asked_by TEXT NOT NULL REFERENCES users(id), asked_at REAL NOT NULL, withdrawn_at REAL);
CREATE INDEX IF NOT EXISTS client_questions_by_case ON client_questions(case_id);
-- One answer per question, kept for good. official_revision_id: what the official copy held at that moment.
CREATE TABLE IF NOT EXISTS client_answers(question_id TEXT PRIMARY KEY REFERENCES client_questions(id),
  answer TEXT NOT NULL CHECK(answer IN('yes','no','clarify')), note_enc BLOB NOT NULL, answered_at REAL NOT NULL,
  official_revision_id TEXT NOT NULL REFERENCES revisions(id));
CREATE TRIGGER IF NOT EXISTS client_answers_no_update BEFORE UPDATE ON client_answers BEGIN SELECT RAISE(ABORT,'client answers are immutable'); END;
CREATE TRIGGER IF NOT EXISTS client_answers_no_delete BEFORE DELETE ON client_answers BEGIN SELECT RAISE(ABORT,'client answers are immutable'); END;
-- A "yes" that changes what a recorded instruction asks for. The instruction text itself is never rewritten.
CREATE TABLE IF NOT EXISTS client_updates(question_id TEXT NOT NULL REFERENCES client_questions(id), instruction_id TEXT NOT NULL REFERENCES case_context(id),
  instruction_version INTEGER NOT NULL, kind TEXT NOT NULL, norm TEXT NOT NULL, value_enc BLOB NOT NULL, was_enc BLOB NOT NULL, at REAL NOT NULL,
  PRIMARY KEY(question_id, instruction_id, kind));
-- A partner approving the wording of one paragraph of the official copy, outside a review.
CREATE TABLE IF NOT EXISTS clause_approvals(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), document_id TEXT NOT NULL REFERENCES documents(id),
  block_id TEXT NOT NULL, revision_id TEXT NOT NULL REFERENCES revisions(id), wording_enc BLOB NOT NULL,
  approved_by TEXT NOT NULL REFERENCES users(id), approved_at REAL NOT NULL);

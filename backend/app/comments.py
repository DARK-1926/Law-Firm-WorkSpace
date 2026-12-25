"""Comments anchored to a stable block id (+ quote + offsets). Location is derived per branch head."""
from . import blocks as B, clock, db, revisions as R
from .authz import NotFound, authorize_resource


def add_comment(conn, user_id, branch_id, block_id, body, start=None, end=None, quote=None):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "comment", "branch", branch_id)
        br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
        blocks = R.load_blocks(conn, br["head_revision_id"])
        blk = next((b for b in blocks if b["id"] == block_id), None)
        if blk is None:
            raise NotFound()
        text = B.plain(blk["markup"])
        if not body.strip():
            raise ValueError("Write a comment first.")
        if start is None and end is None:
            s, e = 0, len(text)
        else:
            found = B.locate(text, start, end, quote)
            if found is None:
                raise ValueError("The words you selected have changed. Select them again.")
            s, e = found
        cid = db.new_id("cm")
        conn.execute('INSERT INTO comments(id,case_id,document_id,branch_id,revision_id,block_id,quote,start,"end",author_id,body,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                     (cid, g.case_id, br["document_id"], branch_id, br["head_revision_id"], block_id, text[s:e], s, e, user_id, body[:4000], clock.now()))
        db.audit(conn, user_id, g.case_id, "comment.add", "comment", cid, br["head_revision_id"])
    return cid


def set_state(conn, user_id, comment_id, state):
    with db.tx(conn):
        g = authorize_resource(conn, user_id, "comment", "comment", comment_id)
        conn.execute("UPDATE comments SET state=? WHERE id=?", (state, comment_id))
        conn.execute("INSERT INTO comment_events(comment_id,actor_id,event,ts) VALUES(?,?,?,?)", (comment_id, user_id, state, clock.now()))
        db.audit(conn, user_id, g.case_id, "comment." + state, "comment", comment_id)


def list_for_branch(conn, user_id, branch_id):
    g = authorize_resource(conn, user_id, "read", "branch", branch_id)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    blocks = {b["id"]: b for b in R.load_blocks(conn, br["head_revision_id"])}
    out = []
    for c in conn.execute("SELECT * FROM comments WHERE document_id=? ORDER BY created_at", (br["document_id"],)):
        blk = blocks.get(c["block_id"])
        if blk is None:
            loc, note = "unresolved", "Its paragraph is not in this branch (deleted or not yet merged). Comment kept; saved quote shown."
        elif c["quote"] and c["quote"] not in B.plain(blk["markup"]):
            loc, note = "changed", "The commented words were edited - please re-check this comment."
            if c["branch_id"] != branch_id:
                origin = conn.execute("SELECT name FROM branches WHERE id=?", (c["branch_id"],)).fetchone()
                note = f"Written on the draft '{origin['name'] if origin else '?'}'; this draft words it differently - please re-check."
        else:
            loc, note = "attached", ""
            if c["branch_id"] != branch_id:     # the paragraph is shared, but the comment was not written on this draft
                origin = conn.execute("SELECT name FROM branches WHERE id=?", (c["branch_id"],)).fetchone()
                note = f"Written on the draft '{origin['name'] if origin else '?'}'; the same words are in this one."
        a = conn.execute("SELECT name FROM users WHERE id=?", (c["author_id"],)).fetchone()
        ob = conn.execute("SELECT name FROM branches WHERE id=?", (c["branch_id"],)).fetchone()
        rv = conn.execute("SELECT seq FROM revisions WHERE id=?", (c["revision_id"],)).fetchone()
        out.append({"id": c["id"], "block_id": c["block_id"], "quote": c["quote"], "start": c["start"], "end": c["end"], "body": c["body"],
                    "author": a["name"] if a else "?", "state": c["state"], "location": loc, "location_note": note,
                    "origin_branch": ob["name"] if ob else "?", "origin_revision_seq": rv["seq"] if rv else None, "created_at": c["created_at"]})
    return out

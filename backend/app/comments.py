"""Comments anchored to a stable block id (+ quote + offsets). Location is derived per branch head."""
from . import blocks as B, clock, db, revisions as R, visibility as V
from .authz import AccessRevoked, Forbidden, NotFound, authorize, authorize_resource


def _name_people(conn, case_id, comment_id, internal, mentions):
    """Only someone who can open this case, and see this comment, may be named. One wrong name saves nothing."""
    for person in set(mentions or []):
        try:
            role = authorize(conn, person, "read", case_id).role
        except (NotFound, Forbidden, AccessRevoked):
            raise ValueError("You can only mention people who have access to this case.")
        if internal and not V.sees_internal(role):
            raise ValueError("A firm-only comment cannot mention an outside reviewer.")
        conn.execute("INSERT INTO comment_mentions VALUES(?,?)", (comment_id, person))


def _visible(conn, user_id, action, comment_id):
    """The caller's grant and the comment, or 'not found' when this caller may not know it exists."""
    g = authorize_resource(conn, user_id, action, "comment", comment_id)
    c = conn.execute("SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone()
    if c["internal"] and not V.sees_internal(g.role):
        raise NotFound()
    return g, c


def add_reply(conn, user_id, comment_id, body, mentions=None):
    """An answer under a comment. It is exactly as visible as the comment it answers."""
    with db.tx(conn):
        g, p = _visible(conn, user_id, "comment", comment_id)
        if p["parent_id"]:
            raise ValueError("Reply to the comment itself, not to a reply.")
        if not body.strip():
            raise ValueError("Write a reply first.")
        rid = db.new_id("cm")
        conn.execute("INSERT INTO comments(id,case_id,document_id,branch_id,revision_id,block_id,quote,author_id,body,created_at,internal,parent_id) "
                     "VALUES(?,?,?,?,?,?,'',?,?,?,?,?)",
                     (rid, g.case_id, p["document_id"], p["branch_id"], p["revision_id"], p["block_id"], user_id, body[:4000], clock.now(), p["internal"], p["id"]))
        _name_people(conn, g.case_id, rid, p["internal"], mentions)
        db.audit(conn, user_id, g.case_id, "comment.reply", "comment", rid)
    return rid


def mark_seen(conn, user_id, comment_id):
    """Take one comment or reply off my own "for you" list."""
    with db.tx(conn):
        _visible(conn, user_id, "read", comment_id)
        conn.execute("INSERT OR IGNORE INTO comment_seen VALUES(?,?)", (comment_id, user_id))


def add_comment(conn, user_id, branch_id, block_id, body, start=None, end=None, quote=None, internal=None, mentions=None):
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
        conn.execute('INSERT INTO comments(id,case_id,document_id,branch_id,revision_id,block_id,quote,start,"end",author_id,body,created_at,internal) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (cid, g.case_id, br["document_id"], branch_id, br["head_revision_id"], block_id, text[s:e], s, e, user_id, body[:4000], clock.now(), V.internal_to_write(g.role, internal)))
        _name_people(conn, g.case_id, cid, V.internal_to_write(g.role, internal), mentions)
        db.audit(conn, user_id, g.case_id, "comment.add", "comment", cid, br["head_revision_id"])
    return cid


def set_state(conn, user_id, comment_id, state):
    with db.tx(conn):
        g, c = _visible(conn, user_id, "comment", comment_id)
        if c["parent_id"]:
            raise ValueError("Only a comment can be resolved, not a reply.")
        conn.execute("UPDATE comments SET state=? WHERE id=?", (state, comment_id))
        conn.execute("INSERT INTO comment_events(comment_id,actor_id,event,ts) VALUES(?,?,?,?)", (comment_id, user_id, state, clock.now()))
        db.audit(conn, user_id, g.case_id, "comment." + state, "comment", comment_id)


def list_for_branch(conn, user_id, branch_id):
    g = authorize_resource(conn, user_id, "read", "branch", branch_id)
    br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
    blocks = {b["id"]: b for b in R.load_blocks(conn, br["head_revision_id"])}
    out, replies = [], {}
    for x in conn.execute("SELECT c.*, u.name author FROM comments c LEFT JOIN users u ON u.id=c.author_id "
                          "WHERE c.document_id=? AND c.parent_id IS NOT NULL ORDER BY c.created_at, c.rowid", (br["document_id"],)):
        if V.sees_internal(g.role) or not x["internal"]:
            replies.setdefault(x["parent_id"], []).append({"id": x["id"], "author": x["author"] or "?", "body": x["body"], "created_at": x["created_at"]})
    for c in conn.execute("SELECT * FROM comments WHERE document_id=? AND parent_id IS NULL ORDER BY created_at", (br["document_id"],)):
        if c["internal"] and not V.sees_internal(g.role):
            continue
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
                    "author": a["name"] if a else "?", "internal": bool(c["internal"]), "replies": replies.get(c["id"], []), "state": c["state"], "location": loc, "location_note": note,
                    "origin_branch": ob["name"] if ob else "?", "origin_revision_seq": rv["seq"] if rv else None, "created_at": c["created_at"]})
    return out

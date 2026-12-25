import uuid

from conftest import A


def new_op(**kw):
    return {"op_id": "op-" + uuid.uuid4().hex[:12], **kw}


def head(u, bid):
    return u.get(f"/api/branches/{bid}").json()


def block(u, bid, startswith):
    for b in head(u, bid)["blocks"]:
        if b["markup"].startswith(startswith) or startswith in b["markup"]:
            return b
    raise KeyError(startswith)


def edit(u, bid, block_id, new, base=None, note="edit"):
    """Edit one block through the HTTP op endpoint, using the current text as base unless given."""
    if base is None:
        base = next(b["markup"] for b in head(u, bid)["blocks"] if b["id"] == block_id)
    r = u.post(f"/api/branches/{bid}/ops", {"op": new_op(changes=[{"block_id": block_id, "base": base, "new": new}], note=note)})
    assert r.status_code == 200, r.text
    return r.json()


def mkbranch(u, env, name, from_branch=None):
    did, bid, _ = env.ids["agreement_doc"]
    r = u.post(f"/api/documents/{did}/branches", {"name": name, "from_branch_id": from_branch or bid})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def text_of(u, bid):
    from app.blocks import plain
    return "\n".join(plain(b["markup"]) for b in head(u, bid)["blocks"])

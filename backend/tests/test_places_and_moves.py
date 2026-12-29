"""Who is working where (memory only), and where a new paragraph lands when its neighbour moves."""
import json

from conftest import A
from helpers import head, mkbranch, new_op
from test_task3_realtime import Sock, rt  # noqa: F401  (rt is the live test client)


def focus(sock, block_id, branch=None):
    sock.ws.send_text(json.dumps({"type": "focus", "branch_id": branch or sock.branch, "block_id": block_id}))


def places_until(sock, wanted):
    """Read presence pushes until the list of (name, paragraph) is the wanted one."""
    for _ in range(10):
        got = [(p["name"], p["block_id"]) for p in sock.recv_type("presence")["places"]]
        if got == wanted:
            return
    raise AssertionError(f"never saw {wanted}")


def test_others_see_which_paragraph_someone_is_in(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    blocks = head(users["arjun"], main)["blocks"]
    a, n = Sock(rt, users["arjun"], main), Sock(rt, users["nisha"], main)
    focus(a, blocks[1]["id"])
    places_until(n, [("Arjun Rao", blocks[1]["id"])])
    focus(a, blocks[2]["id"])
    places_until(n, [("Arjun Rao", blocks[2]["id"])])
    focus(a, None)
    places_until(n, [])
    focus(a, blocks[0]["id"])
    places_until(n, [("Arjun Rao", blocks[0]["id"])])
    a.close()
    places_until(n, [])                        # leaving takes the marker away
    n.close()


def test_a_marker_needs_a_subscription_and_a_sensible_value(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    other = mkbranch(users["arjun"], env, "elsewhere")
    a, n = Sock(rt, users["arjun"], main), Sock(rt, users["nisha"], main)
    focus(a, "b_x", branch=other)              # not subscribed to that draft: ignored
    focus(a, "x" * 500)                        # absurd value: ignored
    focus(a, {"not": "text"})
    focus(a, "b_ok")
    places_until(n, [("Arjun Rao", "b_ok")])
    a.close(); n.close()


def test_marker_goes_when_access_is_removed(env, users, rt):
    did, main, _ = env.ids["agreement_doc"]
    a, n = Sock(rt, users["arjun"], main), Sock(rt, users["nisha"], main)
    focus(n, "b_ok")
    places_until(a, [("Nisha Verma", "b_ok")])
    r = users["maya"].delete(f"/api/cases/{A}/members/{users['nisha'].id}")
    assert r.status_code == 200, r.text
    n.recv_type("access_revoked")
    places_until(a, [])
    a.close(); n.close()


def test_a_new_paragraph_follows_a_neighbour_that_moved_in_the_same_save(env, users):
    did, main, _ = env.ids["agreement_doc"]
    br = mkbranch(users["arjun"], env, "move-and-add")
    ids = [b["id"] for b in head(users["arjun"], br)["blocks"]]
    first, second = ids[0], ids[1]
    op = new_op(inserts=[{"block": {"id": "b_newone00001", "type": "paragraph", "level": 0, "markup": "Added"}, "after_id": first}],
                moves=[{"block_id": first, "after_id": second}])
    r = users["arjun"].post(f"/api/branches/{br}/ops", {"op": op})
    assert r.status_code == 200, r.text
    after = [b["id"] for b in head(users["arjun"], br)["blocks"]]
    assert after[:3] == [second, first, "b_newone00001"]

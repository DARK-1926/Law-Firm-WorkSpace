"""Tasks and the case home page: who may see and change them, what is stored, and who is working now."""
from app import db
from app.hub import Conn, hub

CASE = "A-ACQ-001"


def overview(who):
    return who.get(f"/api/cases/{CASE}").json()


def person(who, name):
    return next(m["user_id"] for m in overview(who)["team"] if m["name"].lower().startswith(name))


def add(who, **fields):
    return who.post(f"/api/cases/{CASE}/tasks", {"title": "Call the client about schedule B", **fields})


def find(who, task_id):
    return next((t for t in overview(who)["tasks"] if t["id"] == task_id), None)


def test_a_task_reaches_the_person_and_can_be_ticked_off(env, users):
    arjun, nisha = users["arjun"], users["nisha"]
    main = overview(arjun)["documents"][0]["branches"][0]["id"]
    tid = add(arjun, assignee_id=person(arjun, "nisha"), due_date="2027-02-03", branch_id=main).json()["id"]
    seen = find(nisha, tid)
    assert seen["title"] == "Call the client about schedule B" and seen["due_date"] == "2027-02-03"
    assert seen["branch_id"] == main and seen["document"] and not seen["done"]
    assert nisha.patch(f"/api/tasks/{tid}", {"done": True}).status_code == 200
    assert find(arjun, tid)["done"]
    actions = [a["action"] for a in overview(arjun)["activity"]]
    assert "task.create" in actions and "task.done" in actions


def test_another_firm_learns_nothing(env, users):
    tid = add(users["arjun"], assignee_id=person(users["arjun"], "nisha")).json()["id"]
    leena = users["leena"]
    assert leena.get(f"/api/cases/{CASE}").status_code == 404
    assert add(leena, assignee_id="x").status_code == 404
    assert leena.patch(f"/api/tasks/{tid}", {"done": True}).status_code == 404
    assert leena.delete(f"/api/tasks/{tid}").status_code == 404


def test_an_outside_reviewer_sees_only_their_own_tasks(env, users):
    arjun, kabir = users["arjun"], users["kabir"]
    internal = add(arjun, assignee_id=person(arjun, "nisha")).json()["id"]
    theirs = add(arjun, assignee_id=person(arjun, "kabir")).json()["id"]
    assert [t["id"] for t in overview(kabir)["tasks"]] == [theirs]
    assert add(kabir, assignee_id=person(arjun, "kabir")).status_code == 403
    assert kabir.patch(f"/api/tasks/{internal}", {"done": True}).status_code == 404
    assert kabir.patch(f"/api/tasks/{theirs}", {"assignee_id": person(arjun, "arjun")}).status_code == 403
    assert kabir.delete(f"/api/tasks/{theirs}").status_code == 403
    assert kabir.patch(f"/api/tasks/{theirs}", {"done": True}).status_code == 200


def test_bad_values_are_refused(env, users, conn):
    arjun = users["arjun"]
    outsider = conn.execute("SELECT id FROM users WHERE username='leena'").fetchone()["id"]
    nisha = person(arjun, "nisha")
    assert add(arjun, assignee_id=outsider).status_code == 400
    assert add(arjun, assignee_id=nisha, title="   ").status_code == 400
    assert add(arjun, assignee_id=nisha, due_date="next week").status_code == 400
    other = conn.execute("SELECT b.id FROM branches b JOIN documents d ON d.id=b.document_id WHERE d.case_id<>?", (CASE,)).fetchone()
    assert add(arjun, assignee_id=nisha, branch_id=other["id"] if other else "br_nothing").status_code == 404


def test_the_title_is_not_readable_in_the_database_or_the_log(env, users, conn):
    add(users["arjun"], assignee_id=person(users["arjun"], "nisha"), title="SECRETMARKER settle for less")
    stored = b"".join(r["title_enc"] for r in conn.execute("SELECT title_enc FROM tasks"))
    logged = " ".join(r["detail"] for r in conn.execute("SELECT detail FROM audit_log"))
    assert b"SECRETMARKER" not in stored and "SECRETMARKER" not in logged


def test_a_task_stays_when_its_person_is_removed(env, users):
    maya, arjun = users["maya"], users["arjun"]
    nisha = person(maya, "nisha")
    tid = add(arjun, assignee_id=nisha).json()["id"]
    assert maya.delete(f"/api/cases/{CASE}/members/{nisha}").status_code == 200
    kept = find(arjun, tid)
    assert kept and not kept["assignee_active"]
    assert arjun.patch(f"/api/tasks/{tid}", {"assignee_id": person(arjun, "arjun")}).status_code == 200
    assert find(arjun, tid)["assignee_active"]


def test_a_database_from_before_tasks_gets_the_table(env, conn):
    conn.execute("DROP TABLE tasks")
    db.upgrade(conn)
    db.upgrade(conn)
    assert conn.execute("SELECT COUNT(*) n FROM tasks").fetchone()["n"] == 0


def test_working_now_lists_only_people_who_still_have_access(env, users, conn):
    maya = users["maya"]
    main = overview(maya)["documents"][0]["branches"][0]["id"]
    tabs = []
    for name in ("arjun", "arjun", "nisha", "leena"):      # two tabs of one person; one person of another firm
        c = Conn(None)
        row = conn.execute("SELECT id, name FROM users WHERE username=?", (name,)).fetchone()
        c.user_id, c.user_name = row["id"], row["name"]
        c.branch_ids = {main}
        tabs.append(c)
    hub.conns.extend(tabs)
    try:
        names = [w["name"].split()[0] for w in overview(maya)["working_now"]]
        assert names == ["Arjun", "Nisha"]
    finally:
        for c in tabs:
            hub.conns.remove(c)


def test_an_outside_reviewer_sees_no_task_lines_in_activity(env, users):
    add(users["arjun"], assignee_id=person(users["arjun"], "nisha"))
    assert not [a for a in overview(users["kabir"])["activity"] if a["action"].startswith("task.")]
    assert [a for a in overview(users["arjun"])["activity"] if a["action"].startswith("task.")]

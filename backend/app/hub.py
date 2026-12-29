"""WebSocket hub. Every inbound message and every outbound push is authorized again (authorize())."""
import asyncio
import json

from starlette.concurrency import run_in_threadpool

from . import auth, authz, collab, db, revisions as R, visibility
from .authz import AccessRevoked, Forbidden, NotFound


class Conn:
    def __init__(self, ws):
        self.ws = ws
        self.token = None
        self.user_id = None
        self.user_name = None
        self.branch_ids: set[str] = set()
        self.places: dict[str, str] = {}      # branch_id -> paragraph this tab is working in (memory only, never stored)


class Hub:
    def __init__(self):
        self.conns: list[Conn] = []
        self.locks: dict[str, asyncio.Lock] = {}
        self.loop = None

    def lock(self, branch_id):
        return self.locks.setdefault(branch_id, asyncio.Lock())

    # ---- sync helpers (run in a thread; each opens its own DB connection)
    @staticmethod
    def check_session(token):
        conn = db.connect()
        try:
            u = auth.user_from_token(conn, token)
            return (u["id"], u["name"]) if u else None
        finally:
            conn.close()

    @staticmethod
    def snapshot(user_id, branch_id):
        """Authorize read, then load the branch head. Raises authz errors."""
        conn = db.connect()
        try:
            authz.authorize_resource(conn, user_id, "read", "branch", branch_id)
            br = conn.execute("SELECT * FROM branches WHERE id=?", (branch_id,)).fetchone()
            rev = R.get_revision(conn, br["head_revision_id"])
            conflicts = conn.execute("SELECT id,block_id,kind FROM edit_conflicts WHERE branch_id=? AND status='open'", (branch_id,)).fetchall()
            return {"branch_id": branch_id, "revision_id": rev["id"], "seq": rev["seq"], "blocks": R.load_blocks(conn, rev["id"]),
                    "open_conflicts": [dict(c) for c in conflicts]}
        finally:
            conn.close()

    @staticmethod
    def apply(user_id, branch_id, op):
        conn = db.connect()
        try:
            return collab.apply_op(conn, user_id, branch_id, op)
        finally:
            conn.close()

    # ---- async API
    async def send(self, c: Conn, msg):
        try:
            await c.ws.send_text(json.dumps(msg))
        except Exception:
            pass

    def working_in(self, conn, case_id):
        """Who has which draft of this case open right now (memory only). Called from a request thread."""
        names = {r["id"]: (r["title"], r["name"]) for r in conn.execute(
            "SELECT b.id, b.name, d.title FROM branches b JOIN documents d ON d.id=b.document_id WHERE d.case_id=?", (case_id,))}
        out = {}
        for c in list(self.conns):
            for b in list(c.branch_ids):
                if b not in names or (c.user_id, b) in out:
                    continue
                try:
                    authz.authorize(conn, c.user_id, "read", case_id)
                except (NotFound, Forbidden, AccessRevoked):
                    continue
                out[(c.user_id, b)] = {"user_id": c.user_id, "name": c.user_name, "branch_id": b,
                                       "document": names[b][0], "branch": names[b][1]}
        return sorted(out.values(), key=lambda w: (w["name"], w["document"], w["branch"]))

    async def presence(self, branch_id):
        here = [c for c in self.conns if branch_id in c.branch_ids]
        users = sorted({c.user_name for c in here})
        places = sorted({(c.user_name, c.user_id, c.places[branch_id]) for c in here if branch_id in c.places})
        msg = {"type": "presence", "branch_id": branch_id, "users": users,
               "places": [{"name": n, "user_id": u, "block_id": b} for n, u, b in places]}
        for c in list(self.conns):
            if branch_id in c.branch_ids:
                await self.send(c, msg)

    async def push_branch(self, branch_id, origin=None, firm_only=False):
        """Send the current head to every subscriber that STILL has read access (re-authorized per receiver)."""
        async with self.lock(branch_id):
            for c in list(self.conns):
                if branch_id not in c.branch_ids:
                    continue
                if not await run_in_threadpool(self.check_session, c.token):   # signed out or expired: send nothing
                    await self.close(c)
                    continue
                try:
                    snap = await run_in_threadpool(self.snapshot, c.user_id, branch_id)
                except (NotFound, Forbidden, AccessRevoked):
                    c.branch_ids.discard(branch_id)
                    c.places.pop(branch_id, None)
                    await self.send(c, {"type": "access_revoked", "branch_id": branch_id})
                    await self.presence(branch_id)
                    continue
                if firm_only and not visibility.sees_internal((await run_in_threadpool(self.role_in_case_of, c.user_id, branch_id))[0]):
                    continue          # something only the firm may know about happened: an outsider hears nothing
                snap["type"] = "update"
                snap["origin"] = origin
                await self.send(c, snap)

    def notify_threadsafe(self, branch_id, firm_only=False):
        """For REST routes (merge, restore, AI accept...) that change a branch head."""
        if self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.push_branch(branch_id, firm_only=firm_only), self.loop)

    def kick_threadsafe(self, user_id, case_id=None):
        if self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.kick(user_id, case_id), self.loop)

    async def close(self, c: Conn):
        """End a connection whose session is no longer valid."""
        branches = list(c.branch_ids)
        c.branch_ids.clear()
        await self.send(c, {"type": "error", "code": "unauthenticated"})
        try:
            await c.ws.close(code=4401)
        except Exception:
            pass
        for b in branches:
            await self.presence(b)

    async def close_token(self, token):
        for c in list(self.conns):
            if c.token == token:
                await self.close(c)

    def close_token_threadsafe(self, token):
        """Logout: cut every live connection that was opened with this session."""
        if self.loop and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.close_token(token), self.loop)

    @staticmethod
    def role_in_case_of(user_id, branch_id):
        conn = db.connect()
        try:
            g = authz.authorize_resource(conn, user_id, "read", "branch", branch_id)
            return g.role, authz.resolve_case(conn, "branch", branch_id)
        finally:
            conn.close()

    async def kick(self, user_id, case_id=None):
        """Membership changed: re-check every subscription of that user; drop and tell the ones no longer allowed."""
        for c in list(self.conns):
            if c.user_id != user_id:
                continue
            for b in list(c.branch_ids):
                try:
                    role, its_case = await run_in_threadpool(self.role_in_case_of, user_id, b)
                except (NotFound, Forbidden, AccessRevoked):
                    c.branch_ids.discard(b)
                    c.places.pop(b, None)
                    await self.send(c, {"type": "access_revoked", "branch_id": b, "case_id": case_id})
                    await self.presence(b)
                    continue
                if its_case == case_id:                       # still a member: tell the open tab its role now
                    await self.send(c, {"type": "role_changed", "branch_id": b, "role": role})

    async def handle(self, ws):
        c = Conn(ws)
        self.conns.append(c)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                    if not isinstance(msg, dict):
                        raise ValueError("not an object")
                except Exception:
                    await self.send(c, {"type": "error", "code": "bad_message"})
                    continue
                t = msg.get("type")
                if t == "auth":
                    who = await run_in_threadpool(self.check_session, msg.get("token"))
                    if not who:
                        await self.send(c, {"type": "error", "code": "unauthenticated"})
                        continue
                    c.token = msg["token"]
                    c.user_id, c.user_name = who
                    await self.send(c, {"type": "auth_ok", "user": c.user_name})
                    continue
                # every other message: the session must still be valid (logout / expiry)
                who = await run_in_threadpool(self.check_session, c.token) if c.token else None
                op = msg.get("op") if isinstance(msg.get("op"), dict) else {}
                if not who:
                    await self.send(c, {"type": "error", "code": "unauthenticated", "op_id": op.get("op_id")})
                    continue
                bid = msg.get("branch_id")
                if t == "subscribe":
                    try:
                        snap = await run_in_threadpool(self.snapshot, c.user_id, bid)
                    except AccessRevoked:
                        await self.send(c, {"type": "access_revoked", "branch_id": bid})
                        continue
                    except (NotFound, Forbidden):
                        await self.send(c, {"type": "error", "code": "not_found", "branch_id": bid})
                        continue
                    c.branch_ids.add(bid)
                    snap["type"] = "snapshot"
                    await self.send(c, snap)
                    await self.presence(bid)
                elif t == "unsubscribe":
                    c.branch_ids.discard(bid)
                    c.places.pop(bid, None)
                    await self.presence(bid)
                elif t == "focus":                      # "I am working in this paragraph"
                    block = msg.get("block_id")
                    if not isinstance(bid, str) or bid not in c.branch_ids or not (block is None or (isinstance(block, str) and len(block) <= 80)):
                        continue
                    try:
                        await run_in_threadpool(self.role_in_case_of, c.user_id, bid)
                    except (NotFound, Forbidden, AccessRevoked):
                        c.branch_ids.discard(bid)
                        c.places.pop(bid, None)
                        await self.send(c, {"type": "access_revoked", "branch_id": bid})
                        await self.presence(bid)
                        continue
                    if c.places.get(bid) != block:
                        if block is None:
                            c.places.pop(bid, None)
                        else:
                            c.places[bid] = block
                        await self.presence(bid)
                elif t == "op":
                    try:
                        res = await run_in_threadpool(self.apply, c.user_id, bid, op)
                    except AccessRevoked:
                        c.branch_ids.discard(bid)
                        c.places.pop(bid, None)
                        await self.send(c, {"type": "access_revoked", "branch_id": bid, "op_id": op.get("op_id"), "saved": False})
                        await self.presence(bid)
                        continue
                    except (NotFound, Forbidden):
                        await self.send(c, {"type": "op_rejected", "branch_id": bid, "op_id": op.get("op_id"), "code": "forbidden", "saved": False})
                        continue
                    except collab.BadOp as e:
                        await self.send(c, {"type": "op_rejected", "branch_id": bid, "op_id": op.get("op_id"), "code": "bad_op", "detail": str(e), "block_id": e.block_id, "saved": False})
                        continue
                    except Exception:
                        await self.send(c, {"type": "op_rejected", "branch_id": bid, "op_id": op.get("op_id"), "code": "server_error", "saved": False})
                        continue
                    await self.send(c, {"type": "op_result", "branch_id": bid, "result": res})
                    if (not res["duplicate"] and res["touched"]) or res["conflicts"]:
                        await self.push_branch(bid, origin=res["op_id"])
                elif t == "ping":
                    await self.send(c, {"type": "pong", "t": msg.get("t")})
        except Exception:
            pass
        finally:
            if c in self.conns:
                self.conns.remove(c)
            for b in list(c.branch_ids):
                try:
                    await self.presence(b)
                except Exception:
                    pass


hub = Hub()

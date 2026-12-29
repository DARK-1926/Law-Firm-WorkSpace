"use client";
import SpotlightLink from "../components/SpotlightLink";
import { useEffect, useState } from "react";
import { initials, tint } from "../lib/people";
import { api, getToken, setToken } from "../lib/api";
import CaseView from "../components/CaseView";
import Editor from "../components/Editor";
import ReviewScreen from "../components/ReviewScreen";
import ClientQuestions from "../components/ClientQuestions";
import Tour, { Welcome, tourSteps, tourSeen, markTourSeen, type Step } from "../components/Tour";

const TEST_USERS = [
  ["maya", "Maya Sen", "Partner - Mehta & Rao (Sahyadri + Aravali)", "Demo-Maya-2027!"],
  ["arjun", "Arjun Rao", "Editor - Mehta & Rao (Sahyadri + Aravali)", "Demo-Arjun-2027!"],
  ["nisha", "Nisha Verma", "Editor - Mehta & Rao (Sahyadri only)", "Demo-Nisha-2027!"],
  ["kabir", "Kabir Das", "Invited reviewer (Sahyadri only)", "Demo-Kabir-2027!"],
  ["leena", "Leena Shah", "Partner - Iyer & Menon (Malabar only)", "Demo-Leena-2027!"],
  ["priya", "Priya Nair", "Client - Sahyadri (sees only questions sent to them)", "Demo-Priya-2027!"],
];

function Login({ onDone, onTour }: { onDone: () => void; onTour: (user: string) => Promise<void> }) {
  const [u, setU] = useState(""); const [p, setP] = useState(""); const [err, setErr] = useState("");
  const [offer, setOffer] = useState(false);                                   // someone who has not seen the tour is asked once
  useEffect(() => { if (!tourSeen() && !window.location.hash.includes("invite=")) setOffer(true); }, []);
  const noThanks = () => { markTourSeen(); setOffer(false); };
  const startTour = async (user: string) => { noThanks(); try { await onTour(user); } catch (e: any) { setErr(e.message); } };
  const submit = async (user: string, pass: string) => {
    try { const r = await api("/api/login", { body: { username: user, password: pass } }); setToken(r.token); onDone(); }
    catch (e: any) { setErr(e.message); }
  };
  return (
    <div className="login">
      <header className="top"><Brand tag="Draft, review, approve" /></header>
      <header className="band big">
        <div>
          <span className="eyebrow">Demo · no signup</span>
          <h1>Draft, review,<br /><em>approve.</em></h1>
          <p>A workspace where a legal team drafts together and a partner approves the exact words.</p>
          <button className="tourStart" onClick={() => setOffer(true)}>Take the tour</button>
        </div>
      </header>
      <section className="desk">
      <div className="deskHead"><span className="dot" aria-hidden="true" /><b>Pick a test account</b><span className="small">Sample cases with made-up data</span></div>
      <div className="deskMain">
      {err && <div className="banner danger" role="alert">{err}</div>}
      <div className="accounts">
      {TEST_USERS.map(([un, name, role, pw]) => <button key={un} className="userbtn" onClick={() => submit(un, pw)}><span className="avatar" aria-hidden="true" style={{ background: tint(name) }}>{initials(name)}</span><b>{name}</b><span className="small">{role}</span></button>)}
      </div>
      <div className="loginForm"><input placeholder="username" aria-label="Username" value={u} onChange={(e) => setU(e.target.value)} /><input placeholder="password" aria-label="Password" type="password" value={p} onChange={(e) => setP(e.target.value)} onKeyDown={(e) => e.key === "Enter" && submit(u, p)} />
        <button onClick={() => submit(u, p)}>Sign in</button></div>
      </div>
      </section>
      <Foot />
      {offer && <Welcome onPick={startTour} onSkip={noThanks} />}
    </div>
  );
}

function Brand({ tag }: { tag: string }) {
  return <a href="#/" className="brand"><span className="logo" aria-hidden="true">W</span><span className="brandText">Workspace<small>{tag}</small></span></a>;
}

function Foot() {
  return <footer className="foot"><b>Workspace</b><span>A demo prototype for legal drafting teams. It does not give legal advice.</span></footer>;
}

// here, not inside a case: someone who has no case yet must still be able to accept
function AcceptInvite({ onDone }: { onDone: () => void }) {
  const linked = new URLSearchParams(window.location.hash.split("?")[1] || "").get("invite") || "";     // opened from an invitation link
  const [token, setTok] = useState(linked); const [msg, setMsg] = useState("");
  const accept = async () => {
    try { await api("/api/invitations/accept", { body: { token: token.trim() } }); setTok(""); setMsg("Invitation accepted."); onDone(); }
    catch (e: any) { setMsg(e.message); }
  };
  return (
    <details className="more" open={!!linked}><summary>Have an invitation?</summary>
      <div className="row"><input placeholder="paste invitation token" aria-label="Invitation token" value={token} onChange={(e) => setTok(e.target.value)} /><button className="ghost" onClick={accept}>Accept</button></div>
      {msg && <div className="small" role="status">{msg}</div>}
    </details>
  );
}

function Cases({ me, go, onChanged }: { me: any; go: (h: string) => void; onChanged: () => void }) {
  return (
    <div className="shell">
      <header className="band big">
        <div><span className="eyebrow">Your workspace</span><h1>Your <em>cases</em></h1><p>Only cases you currently have access to are listed. Anything else is simply not found.</p></div>
      </header>
      <div className="desk">
      <div className="deskHead"><span className="dot" aria-hidden="true" /><b>Cases</b></div>
      <div className="content">
        {me.cases.length === 0 && <p className="empty">You have no case access.</p>}
        <div className="list">
          {me.cases.map((c: any, i: number) => <SpotlightLink key={c.id} className="item caseItem" href={`#/case/${c.id}/home`}><span className="num">{String(i + 1).padStart(2, "0")}</span><span className="itemName"><b>{c.name}</b><span className="small">{c.code}, {c.client}, {c.firm}</span></span><span className="chip">{c.role.replace("_", " ")}</span></SpotlightLink>)}
        </div>
        <AcceptInvite onDone={onChanged} />
      </div>
      </div>
    </div>
  );
}

export default function Home() {
  const [hash, setHash] = useState("");
  const [me, setMe] = useState<any>(null);
  const [ready, setReady] = useState(false);
  const [tour, setTour] = useState<Step[] | null>(null);

  const loadMe = async () => {
    if (!getToken()) { setMe(null); setReady(true); return; }
    // A dropped network or a restarting server is not a sign-out: keep the screen (and any unsent text) as it is.
    // api() removes the token only when the server answers 401.
    try { setMe(await api("/api/me")); } catch { if (!getToken()) setMe(null); }
    setReady(true);
  };
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    on(); window.addEventListener("hashchange", on); loadMe();
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => { if (me) { const t = setInterval(loadMe, 6000); return () => clearInterval(t); } }, [!!me]);

  const go = (h: string) => { window.location.hash = h; };
  // Started from the sign-in page with a demo account to use, or from the header for whoever is signed in.
  const startTour = async (user?: string) => {
    if (user) {
      const pass = TEST_USERS.find((u) => u[0] === user)![3];
      setToken((await api("/api/login", { body: { username: user, password: pass } })).token);
    }
    const mine = await api("/api/me"), name = mine.user.name.split(" ")[0];
    if (mine.is_client) setTour(tourSteps({ name, role: "client" }));
    else {
      const open = window.location.hash.match(/^#\/case\/([^/?]+)/)?.[1];
      const k = mine.cases.find((c: any) => c.id === open) || mine.cases.find((c: any) => c.id === "A-ACQ-001") || mine.cases[0];
      if (k) {
        const c = await api(`/api/cases/${k.id}`);
        const doc = c.documents.find((x: any) => /agreement/i.test(x.title)) || c.documents[0];
        setTour(tourSteps({ name, role: k.role, caseId: k.id, branchId: doc?.branches[0]?.id }));
      }
    }
    setMe(mine);
  };
  if (!ready) return null;
  if (!me) return <Login onDone={() => { setTour(null); loadMe(); if (!window.location.hash.includes("invite=")) go("#/"); }} onTour={startTour} />;

  // Unsent edits live only in this browser. Signing out removes them (shared computer), but never without asking.
  const signOut = async () => {
    const mine = Object.keys(localStorage).filter((k) => k.startsWith(`ws_unsent:${me.user.id}:`));
    if (mine.length && !window.confirm("You have edits that were NOT saved to the server. They exist only in this browser.\n\nOK = sign out and DELETE them.\nCancel = stay signed in (copy the text, or reopen the draft so it can be sent).")) return;
    try { await api("/api/logout", { method: "POST" }); } catch { /* */ }
    mine.forEach((k) => localStorage.removeItem(k));
    setToken(null); setMe(null); go("#/");
  };

  const path = hash.replace(/^#/, "").split("?")[0];
  const parts = path.split("/").filter(Boolean);
  let view: any;
  if (me.is_client) view = <ClientQuestions />;                    // a client has no cases, drafts or reviews to open
  else if (parts[0] === "case") view = <CaseView key={parts[1]} caseId={parts[1]} tab={parts[2] || "home"} me={me.user} go={go} />;
  else if (parts[0] === "branch") view = <Editor key={parts[1]} branchId={parts[1]} me={me.user} go={go} />;
  else if (parts[0] === "review") view = <ReviewScreen key={parts[1]} reviewId={parts[1]} me={me.user} go={go} />;
  else view = <Cases me={me} go={go} onChanged={loadMe} />;

  return (
    <>
      <header className="top">
        <Brand tag={me.firm} />
        <span className="grow" />
        <span className="person"><span className="avatar" aria-hidden="true" style={{ background: tint(me.user.name) }}>{initials(me.user.name)}</span><span className="pname">{me.user.name}</span></span>
        {(me.is_client || me.cases.length > 0) && <button onClick={() => startTour().catch((e) => window.alert(e.message))}>Tour</button>}
        <button className="ghost" onClick={signOut}>Sign out</button>
      </header>
      <main className="screen" key={parts[0] + "/" + (parts[1] || "")}>{view}</main>
      <Foot />
      {tour && <Tour steps={tour} onClose={(finished) => { setTour(null); if (finished) go(tour[0].at); }} />}
    </>
  );
}

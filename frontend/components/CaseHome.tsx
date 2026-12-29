"use client";
import { useState } from "react";
import { api, fmtTime } from "../lib/api";
import { grouped } from "../lib/activity";
import { initials, tint } from "../lib/people";
import { dueLabel, mineFirst, NEXT_STEP } from "../lib/tasks";
import { draftName, snippet, stateName } from "../lib/names";

const SAID: Record<string, string> = { mention: "mentioned you", reply: "replied to you", review: "asks for your approval", clause: "" };

// The first page of a case: what needs doing, what is waiting, who is in which draft, what changed.
export default function CaseHome({ caseId, d, me, run, go }: { caseId: string; d: any; me: any; run: (fn: () => Promise<any>) => Promise<void>; go: (h: string) => void }) {
  const [title, setTitle] = useState("");
  const [who, setWho] = useState("");
  const [due, setDue] = useState("");
  const [branch, setBranch] = useState("");
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const manages = d.role !== "invited_reviewer";
  const people = d.team.filter((m: any) => m.active);
  const assignee = people.some((m: any) => m.user_id === who) ? who : me.id;      // the person picked may since have left
  const tasks = mineFirst<any>(d.tasks, me.id);
  const open = tasks.filter((t) => !t.done), done = tasks.filter((t) => t.done);
  const waiting = d.reviews.filter((r: any) => NEXT_STEP[r.state]);
  const recent = grouped<any>(d.activity.filter((a: any) => a.action !== "file.read")).slice(0, 6);

  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    await run(async () => {
      await api(`/api/cases/${caseId}/tasks`, { body: { title, assignee_id: assignee, due_date: due || null, branch_id: branch || null } });
      setTitle(""); setDue(""); setBranch("");
    });
    setBusy(false);
  };
  const change = (id: string, body: any) => run(() => api(`/api/tasks/${id}`, { method: "PATCH", body }));
  const open_ = (i: any) => go(i.kind === "review" ? `#/review/${i.review_id}` : i.kind === "clause" ? `#/case/${caseId}/pulse` : `#/branch/${i.branch_id}?block=${i.block_id}`);

  const task = (t: any) => {
    const when = t.done ? null : dueLabel(t.due_date);
    return (
      <li key={t.id} className={"task" + (t.done ? " done" : "")}>
        <input type="checkbox" checked={t.done} aria-label={(t.done ? "Reopen: " : "Mark as done: ") + t.title} onChange={(e) => change(t.id, { done: e.target.checked })} />
        <div className="grow">
          <b>{t.title}</b>
          <div className="small meta">
            <span>{t.assignee_id === me.id ? "You" : t.assignee}</span>
            {when && <span className={when.urgent ? "badText" : ""}>{when.text}</span>}
            {t.branch_id && <a href={"#/branch/" + t.branch_id}>Open {t.document} ({draftName(t.branch)})</a>}
          </div>
          {!t.assignee_active && <div className="row"><span className="small warnText">{t.assignee} no longer has access.</span>
            {manages && <select className="small" aria-label={"Give to someone else: " + t.title} value="" onChange={(e) => e.target.value && change(t.id, { assignee_id: e.target.value })}>
              <option value="">Give to…</option>{people.map((m: any) => <option key={m.user_id} value={m.user_id}>{m.name}</option>)}</select>}</div>}
        </div>
        {manages && <button className="quiet small" onClick={() => confirm(`Remove the task "${t.title}"?`) && run(() => api(`/api/tasks/${t.id}`, { method: "DELETE" }))}>Remove</button>}
      </li>);
  };

  return (
    <div className="home">
      <div>
        {d.for_you?.length > 0 && <section aria-labelledby="h-you" className="forYou">
          <h3 id="h-you">For you <span className="count">{d.for_you.length}</span></h3>
          <ul className="plain">{d.for_you.map((i: any) => <li key={i.comment_id || i.review_id || i.block_id + i.text}>
            <div className="grow">{i.kind === "review" && i.by === me.name ? <><b>You</b> sent this; it is waiting for approval</> : <><b>{i.by}</b> {SAID[i.kind]}</>}<div className="said">{snippet(i.text, 110)}</div><div className="small">{fmtTime(i.ts)}</div></div>
            <button onClick={() => open_(i)}>{i.kind === "review" ? "Review" : "Open"}</button>
            {i.comment_id && <button className="ghost small" onClick={() => run(() => api(`/api/comments/${i.comment_id}/seen`, { method: "POST" }))}>Done</button>}
          </li>)}</ul>
        </section>}
        <section aria-labelledby="h-tasks">
          <h3 id="h-tasks">Tasks</h3>
          {open.length === 0 && <p className="empty">{manages ? "No open tasks." : "Nothing is assigned to you right now."}</p>}
          <ul className="plain">{open.map(task)}</ul>
          {done.length > 0 && <details className="more"><summary>{done.length} done</summary><ul className="plain">{done.map(task)}</ul></details>}
          {manages && !adding && <button className="ghost" onClick={() => setAdding(true)}>+ Add task</button>}
          {manages && adding && <form className="box addTask" onSubmit={add}>
            <input className="what" autoFocus placeholder="New task, for example: check the notice period" aria-label="New task" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
            <div className="row">
              <select aria-label="Who does it" value={assignee} onChange={(e) => setWho(e.target.value)}>{people.map((m: any) => <option key={m.user_id} value={m.user_id}>{m.user_id === me.id ? "Me" : m.name}</option>)}</select>
              <input type="date" aria-label="Due date" value={due} onChange={(e) => setDue(e.target.value)} />
              <select aria-label="Which draft" value={branch} onChange={(e) => setBranch(e.target.value)}><option value="">No draft</option>
                {d.documents.flatMap((x: any) => x.branches.map((b: any) => <option key={b.id} value={b.id}>{x.title}: {draftName(b.name)}</option>))}</select>
              <span className="grow" />
              <button type="button" className="quiet" onClick={() => setAdding(false)}>Close</button>
              <button type="submit" disabled={busy || !title.trim()}>Add task</button>
            </div>
          </form>}
        </section>

        {waiting.length > 0 && <section aria-labelledby="h-wait">
          <h3 id="h-wait">Waiting for approval</h3>
          <ul className="plain">{waiting.map((r: any) => <li key={r.id}>
            <div className="grow"><a href={"#/review/" + r.id}><b>{r.title}</b></a><div className="small">{NEXT_STEP[r.state]}</div></div>
            <span className={"chip st-" + r.state.replace(/ /g, "")}>{stateName(r.state)}</span></li>)}</ul>
        </section>}
      </div>

      <div>
        {d.working_now.length > 0 && <section aria-labelledby="h-now">
          <h3 id="h-now">Working now</h3>
          <ul className="plain">{d.working_now.map((w: any) => <li key={w.user_id + w.branch_id}>
            <span className="avatar" aria-hidden="true" style={{ background: tint(w.name) }}>{initials(w.name)}</span>
            <div className="grow"><b>{w.name}{w.user_id === me.id ? " (you)" : ""}</b><div className="small"><a href={"#/branch/" + w.branch_id}>{w.document} ({draftName(w.branch)})</a></div></div></li>)}</ul>
        </section>}

        <section aria-labelledby="h-recent">
          <h3 id="h-recent">Recent changes</h3>
          {recent.length === 0 && <p className="empty">Nothing has happened in this case yet.</p>}
          <ul className="plain">{recent.map((g, i) => <li key={i}>
            <div className="grow"><b>{g.first.actor}</b> {g.text}{g.times > 1 ? `, ${g.times} times` : ""}<div className="small">{fmtTime(g.first.ts)}</div></div></li>)}</ul>
          {recent.length > 0 && <button className="link" onClick={() => go(`#/case/${caseId}/activity`)}>All activity</button>}
        </section>
      </div>
    </div>
  );
}

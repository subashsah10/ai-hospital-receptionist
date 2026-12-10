"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { clock, when, words } from "@/lib/format";

type Visit = { appointment_id: string; status: string; doctor: string; starts_at: string; token_number: number | null };
type Call = {
  journey_id: string; stage: string; safety_state: string; created_at: string; language: string | null;
  live: boolean; verified: boolean; identified: boolean; patient: string | null; appointments: Visit[];
};
type Escalation = {
  escalation_id: string; journey_id: string; reason: string; urgency: string; status: string;
  summary: string; created_at: string; ack_deadline: string;
};
type Event = {
  id: number; journey_id: string | null; event_type: string; actor: string;
  details: Record<string, unknown>; created_at: string;
};

const STAGES = [
  ["INBOUND_TRIAGE", "Call received"], ["VERIFYING_OR_REGISTERING", "Identity"], ["PRE_VISIT_INTAKE", "Intake"],
  ["APPOINTMENT_ORCHESTRATION", "Scheduling"], ["CONFIRMED_AND_PREPPED", "Confirmed"],
  ["IN_HOSPITAL_COORDINATION", "In hospital"], ["POST_VISIT_FOLLOWUP", "Follow-up"],
] as const;
const FAULTS = [
  ["doctors.availability", "Finding free times"], ["appointments.book", "Booking"],
  ["reschedule.mid_write", "Rescheduling, halfway through"], ["billing.status", "Bill status"],
] as const;
const FEED = ["TOOL_CALLED", "KNOWLEDGE_CITED", "VOICE_TURN_TIMED"];
const ACTOR: Record<string, string> = { AI: "AI", DETERMINISTIC_RULE: "Rule", HUMAN_STAFF: "Staff" };
const WS = process.env.NEXT_PUBLIC_STAFF_WS ?? "ws://127.0.0.1:8000/ws/staff";

const short = (id: string | null) => (id ? id.slice(0, 8) : "-");
const detail = (d: Event["details"]) =>
  Object.entries(d)
    .filter(([k]) => !k.endsWith("_id") || k === "doc_id")
    .map(([k, v]) => `${k.replaceAll("_", " ")}: ${v}`)
    .join(", ");

function FeedLine({ e }: { e: Event }) {
  if (e.event_type === "KNOWLEDGE_CITED") return <span>Source cited: <strong>{String(e.details.doc_id)}</strong></span>;
  if (e.event_type === "TOOL_CALLED")
    return <span>{words(String(e.details.tool))}: {words(String(e.details.status))} ({String(e.details.duration_ms)} ms)</span>;
  return (
    <span>
      Voice reply heard after {e.details.total_ms ? `${e.details.total_ms} ms` : "unknown time"}
      {e.details.interrupted ? ", interrupted by caller" : ""}
    </span>
  );
}

export default function Dashboard() {
  const [token, setToken] = useState("");
  const [typed, setTyped] = useState("");
  const [link, setLink] = useState<"off" | "live" | "lost" | "refused">("off");
  const [calls, setCalls] = useState<Call[]>([]);
  const [escalations, setEscalations] = useState<Escalation[]>([]);
  const [events, setEvents] = useState<Event[]>([]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [now, setNow] = useState(0);
  const [note, setNote] = useState("");
  const [fault, setFault] = useState<string>(FAULTS[0][0]);
  const [mode, setMode] = useState("error");
  const refreshSoon = useRef<ReturnType<typeof setTimeout> | null>(null);

  const api = useCallback(
    async (path: string, method = "GET", body?: object) => {
      const r = await fetch(path, {
        method,
        headers: { "X-Staff-Token": token, ...(body ? { "Content-Type": "application/json" } : {}) },
        body: body ? JSON.stringify(body) : undefined,
      });
      const out = r.status === 204 ? null : await r.json();
      if (!r.ok) throw new Error(out?.detail?.code ?? String(r.status));
      return out;
    },
    [token],
  );

  const refresh = useCallback(
    () =>
      api("/api/staff/overview")
        .then((o) => {
          setCalls(o.calls);
          setEscalations(o.escalations);
        })
        .catch(() => {}),
    [api],
  );

  const act = async (what: string, path: string, method = "POST", body?: object) => {
    try {
      await api(path, method, body);
      setNote(`${what}: done.`);
    } catch (e) {
      setNote(`${what} failed: ${words((e as Error).message)}.`);
    }
    void refresh();
  };
  const inject = (what: string, count: number) =>
    act(what, "/api/his/v1/admin/fault-inject", "POST", { point: fault, mode, count });

  useEffect(() => setToken(sessionStorage.getItem("staff") ?? ""), []);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    if (!token) return;
    let ws: WebSocket;
    let stopped = false;
    let retry: ReturnType<typeof setTimeout>;
    const open = () => {
      ws = new WebSocket(WS);
      ws.onopen = () => ws.send(token); // in a message, so it never appears in a URL or access log
      ws.onmessage = (m) => {
        const e = JSON.parse(m.data);
        if (e.event_type === "CONNECTED") {
          setLink("live");
          sessionStorage.setItem("staff", token);
          void refresh();
          void api("/api/staff/audit?limit=100").then(setEvents).catch(() => {});
          return;
        }
        setEvents((old) => [e, ...old.filter((x) => x.id !== e.id)].slice(0, 300));
        if (refreshSoon.current) clearTimeout(refreshSoon.current);
        refreshSoon.current = setTimeout(refresh, 150);
      };
      ws.onclose = (c) => {
        if (stopped) return;
        if (c.code === 4401) {
          sessionStorage.removeItem("staff");
          setToken("");
          setLink("refused");
          return;
        }
        setLink("lost");
        retry = setTimeout(open, 2000);
      };
    };
    open();
    return () => {
      stopped = true;
      clearTimeout(retry);
      ws.close();
    };
  }, [token, api, refresh]);

  // The page loads only the latest 100 events, so fetch the chosen call's own history as well.
  const shown = (calls.find((c) => c.journey_id === chosen) ?? calls[0])?.journey_id;
  useEffect(() => {
    if (!shown || link !== "live") return;
    void api(`/api/staff/audit?journey_id=${shown}&limit=200`)
      .then((mine: Event[]) =>
        setEvents((old) => {
          const seen = new Set(old.map((e) => e.id));
          return [...old, ...mine.filter((e) => !seen.has(e.id))].sort((a, b) => b.id - a.id).slice(0, 500);
        }),
      )
      .catch(() => {});
  }, [shown, link, api]);

  if (!token || link === "off" || link === "refused") {
    return (
      <main className="mx-auto max-w-sm p-8">
        <h1 className="mb-4 text-2xl font-bold">Staff dashboard</h1>
        <form
          className="card flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            setLink("off");
            setToken(typed.trim());
          }}
        >
          <label className="flex flex-col gap-1 font-semibold">
            Staff token
            <input className="field" type="password" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </label>
          <p className="text-sm text-soft">It is the STAFF_TOKEN value in the .env file.</p>
          {link === "refused" && <p role="alert" className="text-sm text-alarm">That token was not accepted.</p>}
          <button className="btn" disabled={!typed.trim()}>Open dashboard</button>
        </form>
      </main>
    );
  }

  const call = calls.find((c) => c.journey_id === chosen) ?? calls[0];
  const at = call ? STAGES.findIndex(([s]) => s === call.stage) : -1;
  const feed = events.filter((e) => call && e.journey_id === call.journey_id && FEED.includes(e.event_type));
  // Urgent first, then callers still on the line, then the longest wait.
  const live = new Set(calls.filter((c) => c.live).map((c) => c.journey_id));
  const groups = [
    ["Live calls", calls.filter((c) => c.live), "No calls right now."],
    ["Ended calls", calls.filter((c) => !c.live), "None in the last 12 hours."],
  ] as const;
  const rank = (e: Escalation) => Number(e.urgency === "URGENT") * 2 + Number(live.has(e.journey_id));
  const queue = [...escalations].sort((a, b) => rank(b) - rank(a) || a.created_at.localeCompare(b.created_at));

  return (
    <main className="mx-auto flex max-w-7xl flex-col gap-4 p-4">
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-bold">Staff dashboard</h1>
        <span className="tag bg-warn-tint text-warn">Synthetic data; transfers and messages are simulated</span>
        <span role="status" className={`tag ${link === "live" ? "bg-brand-tint text-brand-dark" : "bg-alarm-tint text-alarm"}`}>
          {link === "live" ? "Live updates on" : "Connection lost, retrying"}
        </span>
        <p role="status" className="text-sm text-soft">{note}</p>
      </header>

      <section className="card" aria-labelledby="esc">
        <h2 id="esc" className="mb-2 font-bold">Escalations ({queue.length})</h2>
        {!queue.length && <p className="text-sm text-soft">No open escalations.</p>}
        <ul className="flex max-h-72 flex-col gap-2 overflow-y-auto">
          {queue.map((e) => {
            const left = Math.ceil((Date.parse(e.ack_deadline) - now) / 1000);
            const late = e.status === "OPEN" && now > 0 && left <= 0;
            const urgent = e.urgency === "URGENT";
            const path = `/api/his/v1/escalations/${e.escalation_id}`;
            return (
              <li
                key={e.escalation_id}
                className={`flex flex-wrap items-center gap-3 rounded-lg border p-3 ${urgent ? "border-alarm bg-alarm-tint" : "border-line"}`}
              >
                <span className={`tag ${urgent ? "bg-alarm text-white" : "bg-page"}`}>{words(e.urgency)}</span>
                <strong>{words(e.reason)}</strong>
                <span className="text-sm">Call {short(e.journey_id)}, {clock(e.created_at)}{live.has(e.journey_id) ? "" : ", call ended"}</span>
                <span className="min-w-40 flex-1 text-sm">{e.summary}</span>
                {e.status === "ACKNOWLEDGED" ? (
                  <span className="tag bg-brand-tint text-brand-dark">Acknowledged, caller not connected</span>
                ) : late ? (
                  <span className="tag bg-alarm text-white">UNACKNOWLEDGED: no response in time</span>
                ) : (
                  <span className="tag bg-warn-tint text-warn">{now ? `${left} s to acknowledge` : "Waiting"}</span>
                )}
                {e.status === "OPEN" && <button className="btn" onClick={() => act("Acknowledge", `${path}/acknowledge`)}>Acknowledge</button>}
                <button className="btn-plain" onClick={() => act("Close", `${path}/close`)}>Close</button>
              </li>
            );
          })}
        </ul>
      </section>

      <div className="grid gap-4 lg:grid-cols-[16rem_1fr_20rem]">
        <section className="card flex max-h-[40rem] flex-col gap-4 self-start overflow-y-auto" aria-label="Calls">
          {groups.map(([title, list, empty]) => (
            <div key={title}>
              <h2 className="mb-2 font-bold">{title} ({list.length})</h2>
              {!list.length && <p className="text-sm text-soft">{empty}</p>}
              <ul className="flex flex-col gap-2">
                {list.map((c) => (
                  <li key={c.journey_id}>
                    <button
                      onClick={() => setChosen(c.journey_id)}
                      aria-pressed={c.journey_id === call?.journey_id}
                      className={`w-full rounded-lg border p-2 text-left text-sm ${c.journey_id === call?.journey_id ? "border-brand bg-brand-tint" : "border-line"}`}
                    >
                      <strong>{c.patient ?? "Unidentified caller"}</strong>
                      <br />
                      Call {short(c.journey_id)}, {clock(c.created_at)}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>

        <section className="card flex min-w-0 flex-col gap-4" aria-labelledby="journey">
          <h2 id="journey" className="font-bold">
            Patient journey{" "}
            {call && !call.live && <span className="tag bg-page text-sm font-normal">Call ended; journey kept</span>}
          </h2>
          {!call ? (
            <p className="text-sm text-soft">Start a call to see its journey.</p>
          ) : (
            <>
              <ol className="grid grid-cols-7 gap-1 text-center text-xs">
                {STAGES.map(([s, label], i) => (
                  <li key={s} aria-current={i === at ? "step" : undefined} className={i === at ? "font-bold text-brand-dark" : i < at ? "" : "text-soft"}>
                    <span className={`mb-1 block h-2 rounded ${i <= at ? "bg-brand" : "bg-line"}`} />
                    {label}
                  </li>
                ))}
              </ol>
              {call.safety_state !== "NONE" && (
                <p role="alert" className="rounded-lg bg-alarm-tint p-2 text-sm text-alarm">Safety check in progress. Booking is on hold.</p>
              )}
              <dl className="grid grid-cols-[8rem_1fr] gap-y-1 text-sm">
                <dt className="text-soft">Patient</dt><dd>{call.patient ?? "Not identified"}</dd>
                <dt className="text-soft">Identity</dt>
                <dd>{call.verified ? "Verified" : call.identified ? "Verified during the call" : "Not verified"}</dd>
                <dt className="text-soft">Language</dt>
                <dd>{call.language === null ? "Not kept after the call" : call.language === "hi" ? "Hindi / Hinglish" : "English"}</dd>
              </dl>
              {(call.verified || (!call.live && call.identified)) && call.appointments.map((v) => (
                <div key={v.appointment_id} className="flex flex-wrap items-center gap-3 rounded-lg bg-page p-2 text-sm">
                  <span className="flex-1">
                    {v.doctor}, {when(v.starts_at)}. <strong>{words(v.status)}</strong>
                    {v.token_number ? `, token ${v.token_number}` : ""}
                  </span>
                  {v.status !== "COMPLETED" && (
                    <button className="btn-plain" onClick={() => act("Visit update", `/api/his/v1/appointments/${v.appointment_id}/advance-stage`)}>
                      {v.status === "BOOKED" ? "Simulate check-in" : "Simulate visit complete"}
                    </button>
                  )}
                </div>
              ))}
              <div>
                <h3 className="mb-1 text-sm font-bold">Tools, sources and voice timing</h3>
                {!feed.length && <p className="text-sm text-soft">Nothing yet.</p>}
                <ul className="flex max-h-72 flex-col gap-1 overflow-y-auto text-sm">
                  {feed.map((e) => (
                    <li key={e.id} className="flex gap-2">
                      <span className="shrink-0 text-soft">{clock(e.created_at)}</span>
                      <FeedLine e={e} />
                    </li>
                  ))}
                </ul>
              </div>
            </>
          )}
        </section>

        <section className="card flex flex-col gap-3 self-start" aria-labelledby="fault">
          <h2 id="fault" className="font-bold">Hospital system faults <span className="tag bg-warn-tint text-warn">Demo only</span></h2>
          <label className="flex flex-col gap-1 text-sm font-semibold">
            Fail this step
            <select className="field font-normal" value={fault} onChange={(e) => setFault(e.target.value)}>
              {FAULTS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-sm font-semibold">
            With
            <select className="field font-normal" value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="error">Server error (500)</option>
              <option value="timeout">Timeout</option>
            </select>
          </label>
          {/* One retry is automatic, so it takes two failures for the caller to notice one. */}
          <button className="btn" onClick={() => inject("Fail the next attempt", 2)}>Fail the next attempt</button>
          <button className="btn-plain" onClick={() => inject("Keep failing", 20)}>Keep failing</button>
          <button className="btn-plain" onClick={() => act("Restore", "/api/his/v1/admin/fault-inject", "DELETE")}>Restore the system</button>
        </section>
      </div>

      <section className="card" aria-labelledby="audit">
        <h2 id="audit" className="mb-2 font-bold">
          Audit log <span className="text-sm font-normal text-soft">masked, append-only, India time</span>
        </h2>
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-left text-sm">
            <thead className="sticky top-0 bg-white">
              <tr>{["Time", "Call", "By", "Event", "Details"].map((h) => <th key={h} className="py-1 pr-3">{h}</th>)}</tr>
            </thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.id} className="border-t border-line align-top">
                  <td className="whitespace-nowrap py-1 pr-3">{clock(e.created_at)}</td>
                  <td className="pr-3">{short(e.journey_id)}</td>
                  <td className="pr-3">{ACTOR[e.actor] ?? e.actor}</td>
                  <td className="whitespace-nowrap pr-3">{words(e.event_type)}</td>
                  <td>{detail(e.details)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </main>
  );
}

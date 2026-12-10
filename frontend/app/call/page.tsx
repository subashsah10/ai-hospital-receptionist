"use client";

import { Room, RoomEvent, Track } from "livekit-client";
import { useCallback, useEffect, useRef, useState } from "react";

type Call = { call_id: string; call_token: string; voice: { url: string; token: string } };
type Message = { label: string; kind: string; body: string };
type State = { language: "en" | "hi"; verification_pending: boolean; urgent: boolean; inbox: Message[] };
type Caption = { id: string; mine: boolean; text: string };
type Phase = "idle" | "starting" | "live" | "ended";

const AGENT_WAIT_MS = 12000;

/** Tells the worker when reply audio becomes audible here, to measure real latency. */
function watchAudio(track: MediaStreamTrack, onAudible: () => void) {
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 256;
  ctx.createMediaStreamSource(new MediaStream([track])).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  let quietSince = 0;
  let quiet = true;
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(samples);
    const loud = samples.some((v) => Math.abs(v) > 0.01);
    if (loud && quiet) {
      quiet = false;
      onAudible();
    }
    if (loud) quietSince = 0;
    else if (!quietSince) quietSince = performance.now();
    else if (performance.now() - quietSince > 250) quiet = true;
  }, 10);
  return () => {
    clearInterval(timer);
    void ctx.close();
  };
}

export default function CallPage() {
  const [phase, setPhase] = useState<Phase>("idle");
  const [language, setLanguage] = useState<"en" | "hi">("en");
  const [problem, setProblem] = useState("");
  const [agent, setAgent] = useState("");
  const [muted, setMuted] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const [captions, setCaptions] = useState<Caption[]>([]);
  const [state, setState] = useState<State | null>(null);
  const [codeOpen, setCodeOpen] = useState(false);
  const [code, setCode] = useState("");
  const [codeReply, setCodeReply] = useState("");
  const [checking, setChecking] = useState(false);

  const call = useRef<Call | null>(null);
  const room = useRef<Room | null>(null);
  const mic = useRef<MediaStream | null>(null);
  const cleanups = useRef<(() => void)[]>([]);
  const dialog = useRef<HTMLDialogElement>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const api = useCallback(async (path: string, body?: object) => {
    const c = call.current;
    if (!c) throw new Error("no call");
    const r = await fetch(`/api/calls/${c.call_id}${path}`, {
      method: body ? "POST" : "GET",
      headers: { "X-Call-Token": c.call_token, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) throw new Error(String(r.status));
    return r.status === 204 ? null : r.json();
  }, []);

  const hangUp = useCallback(async () => {
    cleanups.current.splice(0).forEach((f) => f());
    const r = room.current;
    room.current = null;
    mic.current?.getTracks().forEach((t) => t.stop());
    mic.current = null;
    if (!call.current && !r) return setPhase("idle"); // no call was made
    const ending = call.current ? api("/end", {}).catch(() => {}) : null;
    call.current = null;
    await ending;
    await r?.disconnect();
    // Keep messages and any emergency advice on screen, but not the code box.
    setState((old) => old && { ...old, verification_pending: false, inbox: old.inbox.filter((m) => m.kind !== "VERIFICATION_CODE") });
    setPhase("ended");
    setAgent("");
    setMuted(false);
  }, [api]);

  const start = async () => {
    setPhase("starting");
    setProblem("");
    setCaptions([]);
    setState(null);
    try {
      // Ask for the microphone before connecting. Until it is allowed, Chrome hides this PC's
      // network address and the audio connection to a local LiveKit server fails.
      mic.current = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch {
      setProblem("The microphone is blocked. Allow it in the browser's address bar, then start the call again.");
      setPhase("idle");
      return;
    }
    try {
      const res = await fetch("/api/calls", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language }),
      });
      if (!res.ok) throw new Error("backend");
      call.current = (await res.json()) as Call;

      const r = new Room();
      room.current = r;
      r.registerTextStreamHandler("lk.transcription", async (reader, who) => {
        const id = reader.info.attributes?.["lk.segment_id"] ?? reader.info.id;
        const mine = who.identity === "caller";
        let text = "";
        for await (const chunk of reader) {
          text += chunk;
          const now = text;
          setCaptions((old) =>
            old.some((c) => c.id === id)
              ? old.map((c) => (c.id === id ? { ...c, text: now } : c))
              : [...old, { id, mine, text: now }],
          );
        }
      });
      r.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind !== Track.Kind.Audio) return;
        const el = track.attach();
        document.body.append(el);
        const stop = watchAudio(track.mediaStreamTrack, () => {
          const note = new TextEncoder().encode(JSON.stringify({ type: "audible", at: Date.now() }));
          void r.localParticipant.publishData(note, { topic: "call", reliable: true }).catch(() => {});
        });
        cleanups.current.push(stop, () => el.remove());
      });
      r.on(RoomEvent.ParticipantAttributesChanged, (changed) => {
        if (changed["lk.agent.state"]) setAgent(changed["lk.agent.state"]);
      });
      r.on(RoomEvent.DataReceived, (data, _who, _kind, topic) => {
        if (topic !== "call") return;
        const { type } = JSON.parse(new TextDecoder().decode(data));
        if (type === "ended") void hangUp(); // the receptionist said goodbye
        if (type === "no_voice")
          setProblem("The receptionist's voice is not working right now. Please end the call and contact the front desk. In an emergency, call 112.");
        if (type !== "interrupted") return;
        setInterrupted(true);
        const t = setTimeout(() => setInterrupted(false), 2500);
        cleanups.current.push(() => clearTimeout(t));
      });
      r.on(RoomEvent.ParticipantDisconnected, () => {
        if (room.current === r) setProblem("The voice service left the call. Please end it and call again.");
      });
      r.on(RoomEvent.Disconnected, () => {
        if (room.current !== r) return;
        setProblem("The call was disconnected. Please call again.");
        void hangUp();
      });
      await r.connect(call.current.voice.url, call.current.voice.token);
      await r.localParticipant.publishTrack(mic.current.getAudioTracks()[0], { source: Track.Source.Microphone });
      const t = setTimeout(() => {
        if (r.remoteParticipants.size === 0)
          setProblem("The voice service has not answered. Check that the voice worker is running.");
      }, AGENT_WAIT_MS);
      cleanups.current.push(() => clearTimeout(t));
      setPhase("live");
    } catch {
      setProblem("Could not start the call. Check that the backend and LiveKit are running, then try again.");
      await hangUp();
    }
  };

  useEffect(() => {
    if (phase !== "live") return;
    const tick = () => api("/state").then(setState).catch(() => {});
    void tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [phase, api]);

  const pending = state?.verification_pending ?? false;
  useEffect(() => {
    setCodeOpen(pending);
    if (pending) {
      setCode("");
      setCodeReply("");
    }
  }, [pending]);
  useEffect(() => {
    if (codeOpen) dialog.current?.showModal();
    else dialog.current?.close();
  }, [codeOpen]);
  useEffect(() => {
    // In braces: scrollIntoView returns a promise in newer Chrome, which React would treat as a cleanup.
    bottom.current?.scrollIntoView({ block: "nearest" });
  }, [captions]);
  useEffect(() => () => void hangUp(), [hangUp]);

  const submitCode = async (e: React.FormEvent) => {
    e.preventDefault();
    setChecking(true);
    try {
      const out = await api("/verify", { code });
      if (out.verification_pending) setCodeReply(out.reply);
      else setCodeOpen(false);
    } catch {
      setCodeReply("Could not check the code. Please try again.");
    }
    setCode("");
    setChecking(false);
  };

  const toggleMute = () => {
    const next = !muted;
    mic.current?.getAudioTracks().forEach((t) => (t.enabled = !next));
    setMuted(next);
  };

  const status =
    phase === "idle" ? "Not in a call"
    : phase === "ended" ? "Call ended"
    : phase === "starting" || !agent || agent === "initializing" ? "Connecting"
    : interrupted ? "You interrupted, listening"
    : agent === "speaking" ? "Receptionist is speaking. You can interrupt."
    : agent === "thinking" ? "Working on it"
    : muted ? "Your microphone is off"
    : "Listening";
  const inCall = phase === "starting" || phase === "live";
  const dot = !inCall ? "bg-line" : interrupted ? "bg-warn" : agent === "speaking" ? "bg-brand" : "bg-brand/50";

  return (
    <main className="mx-auto grid max-w-5xl gap-4 p-4 md:grid-cols-[1fr_20rem] md:p-8">
      <header className="md:col-span-2">
        <p className="tag bg-brand-tint text-brand-dark">Browser Voice Demo</p>
        <h1 className="mt-2 text-2xl font-bold">Hospital reception</h1>
        <p className="text-soft">
          An AI receptionist in English, Hindi and Hinglish. Your voice is processed by a cloud speech service, so use
          only made-up details.
        </p>
      </header>

      <section className="card flex min-h-[28rem] flex-col gap-4" aria-label="Call">
        <div className="flex flex-wrap items-center gap-3">
          {!inCall ? (
            <>
              <button className="btn" onClick={start}>{phase === "ended" ? "Call again" : "Start call"}</button>
              <label className="flex items-center gap-2 text-sm">
                Greeting in
                <select className="field py-1" value={language} onChange={(e) => setLanguage(e.target.value as "en" | "hi")}>
                  <option value="en">English</option>
                  <option value="hi">हिन्दी</option>
                </select>
              </label>
            </>
          ) : (
            <>
              <button className="rounded-lg bg-alarm px-4 py-2 font-semibold text-white" onClick={hangUp}>End call</button>
              <button className="btn-plain" onClick={toggleMute} aria-pressed={muted} disabled={phase !== "live"}>
                {muted ? "Turn microphone on" : "Mute microphone"}
              </button>
              <span className="tag bg-page">
                Language: {(state?.language ?? language) === "hi" ? "हिन्दी / Hinglish" : "English"}
              </span>
            </>
          )}
        </div>

        <p role="status" className={`flex items-center gap-2 font-semibold ${interrupted ? "text-warn" : "text-brand-dark"}`}>
          <span aria-hidden className={`size-3 rounded-full ${dot}`} />
          {status}
        </p>
        {phase === "ended" && !problem && (
          <p className="rounded-lg bg-brand-tint p-3 text-brand-dark">
            The call has ended and your microphone is off. Thank you for calling.
          </p>
        )}
        {problem && <p role="alert" className="rounded-lg bg-alarm-tint p-3 text-alarm">{problem}</p>}
        {state?.urgent && (
          <p role="alert" className="rounded-lg bg-alarm-tint p-3 font-semibold text-alarm">
            If this is an emergency, call 112 now. A request has been sent to staff (simulated). You are not connected to
            anyone.
          </p>
        )}

        <div className="flex max-h-[26rem] flex-1 flex-col gap-2 overflow-y-auto" aria-label="Captions">
          {captions.length === 0 && <p className="text-soft">Captions appear here during the call. They are not saved.</p>}
          {captions.map((c) => (
            <p key={c.id} className={`max-w-[85%] rounded-xl px-3 py-2 ${c.mine ? "self-end bg-page" : "self-start bg-brand-tint"}`}>
              <span className="sr-only">{c.mine ? "You: " : "Receptionist: "}</span>
              {c.text}
            </p>
          ))}
          <div ref={bottom} />
        </div>
      </section>

      <aside className="card flex flex-col gap-3" aria-label="Simulated messages">
        <h2 className="font-bold">Your phone <span className="tag bg-warn-tint text-warn">SIMULATED</span></h2>
        <p className="text-sm text-soft">No real SMS or WhatsApp is sent.</p>
        {!state?.inbox.length && <p className="text-sm">No messages yet.</p>}
        {state?.inbox.map((m, i) => (
          <div key={i} className="rounded-xl bg-page p-3 text-sm">
            <p className="mb-1 text-xs font-semibold text-warn">{m.label}</p>
            {m.body}
          </div>
        ))}
        {pending && !codeOpen && <button className="btn" onClick={() => setCodeOpen(true)}>Enter code</button>}
      </aside>

      <dialog
        ref={dialog}
        onClose={() => setCodeOpen(false)}
        aria-labelledby="code-title"
        className="m-auto w-80 rounded-xl border border-line p-5 md:ml-[max(2rem,calc(50%-26rem))]"
      >
        <form onSubmit={submitCode} className="flex flex-col gap-3">
          <h2 id="code-title" className="text-lg font-bold">Enter your code</h2>
          <p className="text-sm">Type the 6-digit code from the simulated messages. Do not say it aloud.</p>
          <label className="flex flex-col gap-1 text-sm font-semibold">
            Verification code
            <input
              className="field text-xl tracking-[0.3em]"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              inputMode="numeric"
              autoComplete="one-time-code"
              autoFocus
            />
          </label>
          {codeReply && <p role="alert" className="text-sm text-alarm">{codeReply}</p>}
          <div className="flex gap-2">
            <button className="btn" disabled={code.length !== 6 || checking}>{checking ? "Checking" : "Verify"}</button>
            <button type="button" className="btn-plain" onClick={() => setCodeOpen(false)}>Close</button>
          </div>
        </form>
      </dialog>
    </main>
  );
}

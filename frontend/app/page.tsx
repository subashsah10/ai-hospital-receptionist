import Link from "next/link";

export default function Home() {
  return (
    <main className="mx-auto flex max-w-xl flex-col gap-4 p-8">
      <h1 className="text-2xl font-bold">Hospital Receptionist</h1>
      <p>Prototype by Team Diffusers for Code Red &rsquo;26. All patients, doctors and messages are synthetic.</p>
      <div className="flex gap-3">
        <Link className="btn" href="/call">Call reception</Link>
        <Link className="btn-plain self-center" href="/dashboard">Staff dashboard</Link>
      </div>
    </main>
  );
}

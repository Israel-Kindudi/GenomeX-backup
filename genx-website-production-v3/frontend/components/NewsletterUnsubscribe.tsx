"use client";

import { useState } from "react";
import { api } from "@/lib/api";

export default function NewsletterUnsubscribe({ token }: { token: string }) {
  const [complete, setComplete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function unsubscribe() {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/newsletter/unsubscribe?token=${encodeURIComponent(token)}`, {});
      setComplete(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The unsubscribe request failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto max-w-xl p-8 text-slate-100">
      <h1 className="text-2xl font-semibold">Email preferences</h1>
      {complete ? (
        <p className="mt-4 text-emerald-300">You have been unsubscribed from GenX newsletter emails.</p>
      ) : (
        <>
          <p className="mt-3 text-sm text-slate-300">
            Confirm that you want to stop receiving GenX newsletter emails.
          </p>
          <button
            type="button"
            disabled={busy || !token}
            onClick={() => void unsubscribe()}
            className="mt-5 rounded-lg bg-rose-800 px-4 py-2 text-sm disabled:opacity-50"
          >
            {busy ? "Updating…" : "Unsubscribe"}
          </button>
        </>
      )}
      {!token && <p role="alert" className="mt-4 text-sm text-rose-300">The unsubscribe link is missing its token.</p>}
      {error && <p role="alert" className="mt-4 text-sm text-rose-300">{error}</p>}
    </main>
  );
}

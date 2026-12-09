"use client";

/** Reset password: the page the emailed link opens. Choose a new password, then sign in. */
import Link from "next/link";
import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";

import { resetPassword } from "@/lib/auth";

import styles from "../login.module.css";
import { AuthShell } from "../shell";

function ResetForm() {
  const token = useSearchParams().get("token") ?? "";
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState("");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    if (password.length < 8) return setError("Use at least 8 characters.");
    if (password !== again) return setError("The two passwords don't match.");
    setBusy(true);
    const r = await resetPassword(token, password);
    setBusy(false);
    if (r.ok) setDone(true);
    else setError(r.error ?? "Something went wrong. Try again.");
  }

  if (!token) {
    return (
      <>
        <h1 className={styles.heading}>Choose a new password</h1>
        <p className={styles.error} role="alert">This page needs the link from your email.</p>
        <p className={styles.forgot}><Link className={styles.link} href="/login/forgot">Ask for a new link</Link></p>
      </>
    );
  }
  if (done) {
    return (
      <>
        <h1 className={styles.heading}>Password changed</h1>
        <p className={styles.notice} role="status">Your new password is set. Sign in with it now.</p>
        <p className={styles.forgot}><Link className={styles.link} href="/login">Sign in</Link></p>
      </>
    );
  }
  return (
    <>
      <h1 className={styles.heading}>Choose a new password</h1>
      <p className={styles.sub}>At least 8 characters.</p>
      <form onSubmit={submit}>
        <div className={styles.field}>
          <label htmlFor="password" className={styles.label}>New password</label>
          <input id="password" type="password" autoComplete="new-password" required minLength={8} value={password}
            onChange={(e) => setPassword(e.target.value)} className={styles.input} />
        </div>
        <div className={styles.field}>
          <label htmlFor="again" className={styles.label}>Type it again</label>
          <input id="again" type="password" autoComplete="new-password" required minLength={8} value={again}
            onChange={(e) => setAgain(e.target.value)} className={styles.input} />
        </div>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <button type="submit" disabled={busy} className={styles.button}>{busy ? "Saving…" : "Save new password"}</button>
      </form>
      {error.includes("expired") && (
        <p className={styles.forgot}><Link className={styles.link} href="/login/forgot">Ask for a new link</Link></p>
      )}
    </>
  );
}

export default function ResetPasswordPage() {
  return (
    <AuthShell>
      <Suspense fallback={<p className={styles.sub}>Loading…</p>}>
        <ResetForm />
      </Suspense>
    </AuthShell>
  );
}

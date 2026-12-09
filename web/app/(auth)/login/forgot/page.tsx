"use client";

/** Forgot password: ask for the email; Yaxa sends a one-time link if it has a login for it. */
import Link from "next/link";
import { useState } from "react";

import { requestPasswordReset } from "@/lib/auth";

import styles from "../login.module.css";
import { AuthShell } from "../shell";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState("");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const r = await requestPasswordReset(email.trim());
    setBusy(false);
    if (r.ok) setDone(true);
    else setError(r.error ?? "Something went wrong. Try again.");
  }

  return (
    <AuthShell>
      <h1 className={styles.heading}>Reset your password</h1>
      {done ? (
        <>
          <p className={styles.notice} role="status">
            If {email.trim()} has a Yaxa login, we&apos;ve emailed it a link to choose a new password. The link works
            once, for one hour. Check your spam folder if it doesn&apos;t arrive in a few minutes.
          </p>
          <p className={styles.forgot}><Link className={styles.link} href="/login">Back to sign in</Link></p>
        </>
      ) : (
        <>
          <p className={styles.sub}>Enter the email address you sign in with. We&apos;ll email you a link to choose a new password.</p>
          <form onSubmit={submit}>
            <div className={styles.field}>
              <label htmlFor="email" className={styles.label}>Email</label>
              <input id="email" type="email" autoComplete="email" required value={email}
                onChange={(e) => setEmail(e.target.value)} className={styles.input} />
            </div>
            {error && <p className={styles.error} role="alert">{error}</p>}
            <button type="submit" disabled={busy} className={styles.button}>{busy ? "Sending…" : "Email me a link"}</button>
          </form>
          <p className={styles.forgot}><Link className={styles.link} href="/login">Back to sign in</Link></p>
        </>
      )}
    </AuthShell>
  );
}

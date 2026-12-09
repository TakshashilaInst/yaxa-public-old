"use client";

/**
 * Health: what could go wrong this week, for admins and the programme team. One row per check
 * (green / amber / red) with what to do when it isn't green, then Claude spending against the
 * budget, by person and by feature. The server re-checks every 10 minutes and emails the
 * programme team when a check turns red.
 */
import { useCallback, useEffect, useState } from "react";

import { Crumbs, FullPageMessage, LearnHeader, useMe } from "@/features/yaxa/common";
import { yaxa, type Health, type HealthSettings, type HealthStatus } from "@/lib/yaxa-api";

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));
const inr = (x: number) => "₹" + Math.round(x).toLocaleString("en-IN");
const COLOUR: Record<HealthStatus, string> = { ok: "#2e7d32", warn: "#b26a00", bad: "var(--yx-danger)" };
const WORD: Record<HealthStatus, string> = { ok: "Fine", warn: "Watch", bad: "Act now" };

function Dot({ s }: { s: HealthStatus }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, color: COLOUR[s], fontWeight: 600, whiteSpace: "nowrap" }}>
      <span aria-hidden style={{ width: 10, height: 10, borderRadius: "50%", background: COLOUR[s], display: "inline-block" }} />
      {WORD[s]}
    </span>
  );
}

function BudgetForm({ s, onSaved }: { s: HealthSettings; onSaved: () => void }) {
  const [form, setForm] = useState({ ...s, alert_to: s.alert_to.join(", ") });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function save() {
    setBusy(true); setError(null);
    try {
      await yaxa.healthSettings({ ...form, budget_inr: Number(form.budget_inr), budget_days: Number(form.budget_days),
        inr_per_usd: Number(form.inr_per_usd), alert_to: form.alert_to.split(",").map((a) => a.trim()).filter(Boolean) });
      onSaved();
    } catch (e) { setError(errText(e)); }
    setBusy(false);
  }
  const field = (label: string, key: "budget_inr" | "budget_days" | "budget_start" | "inr_per_usd", type = "number", hint = "") => (
    <label style={{ display: "block", marginBottom: 10 }}>
      <b>{label}</b>{hint && <span className="yx-muted"> {hint}</span>}<br />
      <input type={type} value={String(form[key])} onChange={(e) => setForm({ ...form, [key]: e.target.value })} style={{ width: 220 }} />
    </label>
  );
  return (
    <details style={{ marginTop: 16 }}>
      <summary style={{ cursor: "pointer" }}>Change the budget or who gets alerts</summary>
      <div style={{ marginTop: 12 }}>
        {field("Budget for Claude (₹)", "budget_inr")}
        {field("Over how many days", "budget_days")}
        {field("Starting on", "budget_start", "date", "(empty: the first open cohort's start date)")}
        {field("Rupees per US dollar", "inr_per_usd", "number", "(Anthropic bills in dollars)")}
        <label style={{ display: "block", marginBottom: 10 }}>
          <b>Also email alerts to</b><span className="yx-muted"> (admins and the programme team always get them)</span><br />
          <input value={form.alert_to} onChange={(e) => setForm({ ...form, alert_to: e.target.value })} style={{ width: "100%", maxWidth: 480 }}
            placeholder="name@takshashila.org.in, separated by commas" />
        </label>
        <button type="button" className="yx-btn yx-btn-sm" disabled={busy} onClick={save}>{busy ? "Saving…" : "Save"}</button>
        {error && <p className="yx-error" style={{ marginTop: 8 }}>{error}</p>}
      </div>
    </details>
  );
}

export default function HealthPage() {
  const { me, error: meError } = useMe();
  const [h, setH] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => { yaxa.health().then(setH).catch((e) => setError(errText(e))); }, []);
  useEffect(() => { if (me?.can_manage) load(); }, [me, load]);

  if (meError) return <div className="yx"><FullPageMessage><p className="yx-error">{meError}</p></FullPageMessage></div>;
  if (!me) return <div className="yx"><FullPageMessage><p className="yx-muted">Loading…</p></FullPageMessage></div>;
  if (!me.can_manage) return <div className="yx"><FullPageMessage><p>Only an admin or the programme team can see the health page.</p></FullPageMessage></div>;

  const worst = h ? (h.items.some((i) => i.status === "bad") ? "bad" : h.items.some((i) => i.status === "warn") ? "warn" : "ok") : null;
  const sp = h?.spend;
  const checked = h?.checked_at ? new Date(h.checked_at * 1000).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : null;

  return (
    <div className="yx">
      <LearnHeader me={me} />
      <main className="yx-page" style={{ maxWidth: 900 }}>
        <Crumbs items={[{ label: "Cohort brief", href: "/learn/faculty" }, { label: "Health" }]} />
        <h1 style={{ margin: "10px 0 4px" }}>Health</h1>
        <p className="yx-muted" style={{ marginTop: 0, fontSize: 15 }}>
          What could go wrong this week. Yaxa checks every 10 minutes and emails the programme team when something turns red.
          {checked && <> Last background check: {checked}.</>}
        </p>
        {error && <p className="yx-error">{error}</p>}
        {!h ? <p className="yx-muted">Loading…</p> : (
          <>
            <p style={{ fontSize: 17, margin: "18px 0" }}>
              <Dot s={worst!} />{" "}
              {worst === "ok" ? "Nothing needs attention." : worst === "warn" ? "Some things to watch." : "Something needs action now."}
              {" "}<button type="button" className="yx-btn yx-btn-sm" onClick={load} style={{ marginLeft: 8 }}>Check again</button>
            </p>
            <table className="yx-table yx-stack" style={{ width: "100%" }}>
              <thead><tr><th style={{ width: "22%" }}>Check</th><th style={{ width: "13%" }}>Status</th><th>What it shows</th></tr></thead>
              <tbody>
                {h.items.map((i) => (
                  <tr key={i.key}>
                    <td><b>{i.title}</b></td>
                    <td><Dot s={i.status} /></td>
                    <td>{i.value}{i.action && <p style={{ margin: "6px 0 0" }}><b>What to do:</b> {i.action}</p>}</td>
                  </tr>
                ))}
              </tbody>
            </table>

            {sp && (
              <>
                <h2 style={{ fontSize: 20, marginTop: 32 }}>Claude spending</h2>
                <p style={{ marginTop: 0 }}>
                  {inr(sp.spent_inr)} spent since {sp.start} (day {sp.day} of {sp.budget_days}); {inr(sp.today_inr)} today.
                  At the current pace of {inr(sp.pace_inr_per_day)} a day the cohort will spend about <b>{inr(sp.projected_inr)}</b> of
                  the {inr(sp.budget_inr)} budget ({inr(sp.per_day_budget_inr)} a day).
                </p>
                <p className="yx-muted" style={{ fontSize: 14 }}>Estimates from Yaxa&apos;s own log of every Claude call, at Anthropic&apos;s list prices. Anthropic&apos;s invoice is the final word.</p>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 24 }}>
                  <div>
                    <h3 style={{ fontSize: 16 }}>Who spends most</h3>
                    <table className="yx-table" style={{ width: "100%" }}>
                      <tbody>{sp.by_user.slice(0, 15).map((u) => <tr key={u.name}><td>{u.name}</td><td style={{ textAlign: "right" }}>{inr(u.cost_inr)}</td></tr>)}</tbody>
                    </table>
                    {!sp.by_user.length && <p className="yx-muted">No calls yet.</p>}
                  </div>
                  <div>
                    <h3 style={{ fontSize: 16 }}>Which feature</h3>
                    <table className="yx-table" style={{ width: "100%" }}>
                      <tbody>{sp.by_feature.map((f) => <tr key={f.feature}><td>{f.feature}</td><td style={{ textAlign: "right" }}>{inr(f.cost_inr)}</td></tr>)}</tbody>
                    </table>
                  </div>
                </div>
                <BudgetForm key={JSON.stringify(h.settings)} s={h.settings} onSaved={load} />
              </>
            )}
          </>
        )}
      </main>
    </div>
  );
}

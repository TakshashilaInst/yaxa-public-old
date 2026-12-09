/** The sign-in pages' frame: the maroon panel on the left, the form on the right. */
import styles from "./login.module.css";

export function AuthShell({ children }: { children: React.ReactNode }) {
  return (
    <div className={styles.page}>
      <aside className={styles.panel} aria-hidden="true">
        <div className={styles.beam} />
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img className={styles.panelLogo} src="/takshashila-logo-dark-bg.svg" alt="" width={200} height={81} />
        <div className={styles.panelText}>
          <p className={styles.wordmark}>Yaxa</p>
          <p className={styles.pitch}>
            Takshashila&apos;s tutor for public policy. It teaches from our own readings and recordings, and shows you the
            passage behind every answer.
          </p>
        </div>
      </aside>
      <main className={styles.formSide}>
        <div className={styles.formInner}>
          {children}
          <p className={styles.footer}>Takshashila Institution, Bengaluru</p>
        </div>
      </main>
    </div>
  );
}

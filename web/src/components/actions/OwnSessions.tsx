import { useState } from "react";
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { exactTime } from "../../lib/local-time";
import { useServices } from "../../lib/services";
import { Button } from "../ui/Button";
import { Status } from "../views/Fields";
import layout from "../views/MobileRows.module.css";
import { failedBefore, RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";

interface OwnSession {
  id: number;
  label: string;
  ip: string;
  created_at: string;
  last_seen_at: string;
  current: boolean;
}

export const sessionsQuery = queryOptions({
  queryKey: ["own-sessions"],
  queryFn: () =>
    readJSON<{ sessions?: OwnSession[] }>("/api/v1/session/sessions"),
  staleTime: 0,
});

/** Its own component, so that each row is busy by itself. */
function SignOut({ row }: { row: OwnSession }) {
  const services = useServices();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function signOut() {
    setBusy(true);
    try {
      await services.data.write(`/api/v1/session/sessions/${row.id}`, "DELETE");
      services.notifications.notify(`${row.label} signed out.`);
      await queryClient.invalidateQueries({
        queryKey: sessionsQuery.queryKey,
      });
    } catch (error) {
      reportError(error);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Button
      aria-label={`Sign out ${row.label}`}
      loading={busy}
      onPress={() => void signOut()}
    >
      Sign out
    </Button>
  );
}

/** Preferences, Sessions: where this person is signed in. This browser is left by "Sign out" in
 * the account menu, which asks about unsaved text. */
export default function OwnSessions() {
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const sessions = useQuery({ ...sessionsQuery, retryOnMount: false });
  // nothing until the first answer: the loader has it before the page is drawn
  if (!sessions.data && !sessions.error && !failedBefore(sessions)) return null;
  const rows = sessions.data?.sessions ?? [];
  return (
    <div className={styles.sheet}>
      <section aria-labelledby="own-sessions">
        <h2 id="own-sessions">Sessions</h2>
        {!sessions.data ? (
          <RequestState
            error={sessions.error}
            asking={failedBefore(sessions)}
            retry={() => sessions.refetch()}
          />
        ) : rows.length === 0 ? (
          <p className={styles.muted}>No signed-in sessions.</p>
        ) : (
          <div
            className={`${styles.frame} ${layout.stacked}`}
            role="region"
            aria-label="Sessions list"
            tabIndex={0}
          >
            <table className={`${styles.table} ${styles.lineTable}`}>
              <caption className={styles.sr}>Sessions list</caption>
              <thead>
                <tr>
                  <th scope="col">Browser</th>
                  <th scope="col">Address</th>
                  <th scope="col">Last seen</th>
                  <th scope="col">
                    <span className={styles.sr}>Sign out</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id}>
                    <td>
                      <span className="phone-label">Browser</span>
                      {row.label}
                      {row.current && (
                        <span className={styles.cellBadge}>
                          <Status
                            value="current"
                            look={{
                              label: "This session",
                              tone: "neutral",
                              icon: "check",
                            }}
                          />
                        </span>
                      )}
                    </td>
                    <td>
                      <span className="phone-label">Address</span>
                      {row.ip}
                    </td>
                    <td>
                      <span className="phone-label">Last seen</span>
                      {exactTime(new Date(row.last_seen_at))}
                    </td>
                    {/* truly empty for this browser, so that a phone leaves the cell out */}
                    <td>{!row.current && <SignOut row={row} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

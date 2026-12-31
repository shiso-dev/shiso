import { Fragment } from "react";
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { exactTime } from "../../lib/local-time";
import { useServices } from "../../lib/services";
import { HelpTip } from "../ui/Tooltip";
import layout from "../views/MobileRows.module.css";
import { failedBefore, RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";
import { BusyButton, HereBadge } from "./RowParts";
import { browsersQuery } from "./TwoStep";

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

const HELP =
  "Signing out ends the session. A trusted browser still skips the code until you forget it below.";

/** Preferences, Sessions: where this person is signed in. This browser is left by "Sign out" in
 * the account menu, which asks about unsaved text. */
export default function OwnSessions() {
  const services = useServices();
  const queryClient = useQueryClient();
  async function signOut(row: OwnSession) {
    try {
      await services.data.write(`/api/v1/session/sessions/${row.id}`, "DELETE");
      services.notifications.notify(`${row.label} signed out.`);
      await queryClient.invalidateQueries({
        queryKey: sessionsQuery.queryKey,
      });
    } catch (error) {
      reportError(error);
    }
  }
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const sessions = useQuery({ ...sessionsQuery, retryOnMount: false });
  const facts = useQuery({ ...browsersQuery, retryOnMount: false });
  // nothing until the first answer: the loader has it before the page is drawn
  if (!sessions.data && !sessions.error && !failedBefore(sessions)) return null;
  const rows = sessions.data?.sessions ?? [];
  return (
    <div className={styles.sheet}>
      <section aria-labelledby="own-sessions">
        <div className={`${styles.helped} ${styles.headingWithHelp}`}>
          <h2 id="own-sessions">Sessions</h2>
          {/* without two-step sign-in there is no code to skip */}
          {facts.data?.two_step_on && (
            <HelpTip text={HELP} label="Sessions" placement="top" />
          )}
        </div>
        {/* also above older rows: a list that could not be read again is not the current one */}
        {(!sessions.data || sessions.error) && (
          <RequestState
            error={sessions.error}
            asking={failedBefore(sessions)}
            retry={() => sessions.refetch()}
          />
        )}
        {!sessions.data ? null : rows.length === 0 ? (
          // one's own session is always listed, so none means the list was not read
          <p className={styles.muted}>
            Your sessions could not be read. Reload the page.
          </p>
        ) : (
          <div
            className={`${styles.frame} ${layout.stacked}`}
            data-ends-card
            role="region"
            aria-label="Sessions list"
            tabIndex={0}
          >
            <table className={`${styles.table} ${styles.lineTable}`}>
              <caption className={styles.sr}>Sessions list</caption>
              <thead>
                <tr>
                  <th scope="col">Browser</th>
                  <th scope="col">IP address</th>
                  <th scope="col">Signed in</th>
                  <th scope="col">Last seen</th>
                  <th scope="col" className={styles.endColumn}>
                    <span className={styles.sr}>Sign out</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.id}>
                    <td className={styles.badged}>
                      <span className="phone-label">Browser</span>
                      {row.label}
                      {row.current && <HereBadge label="This session" />}
                    </td>
                    <td className={styles.longValue}>
                      <span className="phone-label">IP address</span>
                      {/* a long address breaks after a colon, not inside a group */}
                      {row.ip.split(":").map((group, index) => (
                        <Fragment key={index}>
                          {index > 0 && (
                            <>
                              :<wbr />
                            </>
                          )}
                          {group}
                        </Fragment>
                      ))}
                    </td>
                    <td>
                      <span className="phone-label">Signed in</span>
                      {exactTime(new Date(row.created_at))}
                    </td>
                    <td>
                      <span className="phone-label">Last seen</span>
                      {exactTime(new Date(row.last_seen_at))}
                    </td>
                    {/* truly empty for this browser, so that a phone leaves the cell out */}
                    <td className={styles.endColumn}>
                      {!row.current && (
                        <BusyButton
                          aria-label={`Sign out ${row.label}`}
                          onPress={() => signOut(row)}
                        >
                          Sign out
                        </BusyButton>
                      )}
                    </td>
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

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import layout from "../views/MobileRows.module.css";
import styles from "../views/Views.module.css";
import { BusyButton, HereBadge } from "./RowParts";
import { BROWSERS_KEY, browsersQuery, type TrustedBrowser } from "./TwoStep";

const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { dateStyle: "medium" });

/** Preferences, Trusted browsers: there once two-step is on. A failed read is told by
 * Two-step sign-in, which asks for the same. */
export default function TrustedBrowsers() {
  const services = useServices();
  const queryClient = useQueryClient();
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const facts = useQuery({ ...browsersQuery, retryOnMount: false });
  async function forget(row?: TrustedBrowser) {
    try {
      if (row)
        await services.data.write(
          `/api/v1/session/trusted-browsers/${row.id}`,
          "DELETE",
        );
      else
        await services.data.write(
          "/api/v1/session/forget-trusted-browsers",
          "POST",
        );
      services.notifications.notify(
        row
          ? `${row.label} forgotten. It asks for the code next time.`
          : "Trusted browsers forgotten. Every browser asks for the code next time.",
      );
      await queryClient.invalidateQueries({ queryKey: BROWSERS_KEY });
    } catch (error) {
      reportError(error);
    }
  }
  if (!facts.data?.two_step_on) return null;
  const { browsers } = facts.data;
  return (
    <div className={styles.sheet}>
      <section aria-labelledby="trusted-browsers">
        <h2 id="trusted-browsers">Trusted browsers</h2>
        {browsers.length === 0 ? (
          <p className={styles.muted}>
            {`No trusted browsers. Tick Trust this browser when you enter your code, and it is not asked for there for ${facts.data.days} days.`}
          </p>
        ) : (
          <>
            <p>
              Browsers you trusted at the code step skip the code for{" "}
              {facts.data.days} days.
            </p>
            <div
              className={`${styles.frame} ${layout.stacked}`}
              role="region"
              aria-label="Trusted browsers list"
              tabIndex={0}
            >
              <table className={`${styles.table} ${styles.lineTable}`}>
                <caption className={styles.sr}>Trusted browsers list</caption>
                <thead>
                  <tr>
                    <th scope="col">Browser</th>
                    <th scope="col">Trusted since</th>
                    <th scope="col">Last used</th>
                    <th scope="col">Trusted until</th>
                    <th scope="col" className={styles.endColumn}>
                      <span className={styles.sr}>Forget</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {browsers.map((row) => (
                    <tr key={row.id}>
                      <td className={styles.badged}>
                        <span className="phone-label">Browser</span>
                        {row.label}
                        {row.current && <HereBadge label="This browser" />}
                      </td>
                      <td>
                        <span className="phone-label">Trusted since</span>
                        {day(row.created_at)}
                      </td>
                      <td>
                        <span className="phone-label">Last used</span>
                        {day(row.last_used_at)}
                      </td>
                      <td>
                        <span className="phone-label">Trusted until</span>
                        {day(row.expires_at)}
                      </td>
                      <td className={styles.endColumn}>
                        <BusyButton
                          aria-label={`Forget ${row.label}`}
                          onPress={() => forget(row)}
                        >
                          Forget
                        </BusyButton>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <BusyButton onPress={() => forget()}>Forget all</BusyButton>
          </>
        )}
      </section>
    </div>
  );
}

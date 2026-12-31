import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "react-aria-components";
import { readJSON } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { useServices } from "../../lib/services";
import { FieldGroup, FieldRow } from "../views/FieldInput";
import layout from "../views/MobileRows.module.css";
import { failedBefore, RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";

const BROWSERS_KEY = ["trusted-browsers"];

interface TrustedBrowser {
  id: number;
  label: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  current: boolean;
}
interface TwoStepFacts {
  days: number;
  browsers: TrustedBrowser[];
  two_step_on: boolean;
  two_step_required: boolean;
  two_step_for_everyone: boolean;
}
const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { dateStyle: "medium" });

export const browsersQuery = queryOptions({
  queryKey: BROWSERS_KEY,
  queryFn: () => readJSON<TwoStepFacts>("/api/v1/session/trusted-browsers"),
  staleTime: 0,
});

/** Preferences, Two-step sign-in: allauth's own pages do the work (reauthentication, codes,
 * the authenticator app), so the actions are plain links that load a server page. */
export default function TwoStep() {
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
  if (!facts.data)
    return (
      <div className={styles.sheet}>
        <section aria-labelledby="two-step">
          <h2 id="two-step">Two-step sign-in</h2>
          <RequestState
            error={facts.error}
            asking={failedBefore(facts)}
            retry={() => facts.refetch()}
          />
        </section>
      </div>
    );
  const { two_step_on: on, two_step_required: required, browsers } = facts.data;
  return (
    <div className={styles.sheet}>
      <section aria-labelledby="two-step">
        <h2 id="two-step">Two-step sign-in</h2>
        <div className={styles.groups} data-grid>
          <div className={styles.column}>
            <FieldGroup>
              <FieldRow label="Status" field={false}>
                <span>Your authenticator app is {on ? "on" : "off"}.</span>
              </FieldRow>
              {required && (
                <FieldRow label="Required" field={false}>
                  <span>
                    {facts.data.two_step_for_everyone
                      ? "SHISO asks everyone for it."
                      : "Your role requires it."}
                  </span>
                </FieldRow>
              )}
              <FieldRow label="Actions" field={false}>
                <div className={styles.actions}>
                  {on ? (
                    <>
                      <a
                        className={styles.button}
                        href="/accounts/2fa/recovery-codes/"
                      >
                        Show recovery codes
                      </a>
                      {!required && (
                        <a
                          className={styles.button}
                          href="/accounts/2fa/totp/deactivate/"
                        >
                          Turn off
                        </a>
                      )}
                    </>
                  ) : (
                    <a
                      className={styles.button}
                      href="/accounts/2fa/totp/activate/"
                    >
                      Set up
                    </a>
                  )}
                </div>
              </FieldRow>
            </FieldGroup>
          </div>
        </div>
      </section>
      {on && (
        <section aria-labelledby="trusted-browsers">
          <h2 id="trusted-browsers">Trusted browsers</h2>
          <p>
            Browsers you trusted at the code step skip the code for{" "}
            {facts.data.days} days.
          </p>
          {browsers.length === 0 ? (
            <p className={styles.muted}>
              No trusted browsers. Tick Trust this browser when you enter your
              code to skip it on this browser.
            </p>
          ) : (
            <>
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
                      <th scope="col">
                        <span className={styles.sr}>Forget</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {browsers.map((row) => (
                      <tr key={row.id}>
                        <td>
                          <span className="phone-label">Browser</span>
                          {row.label}
                          {row.current && (
                            <span className={styles.muted}> This browser</span>
                          )}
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
                        <td>
                          <Button
                            className={styles.button}
                            aria-label={`Forget ${row.label}`}
                            onPress={() => void forget(row)}
                          >
                            Forget
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Button className={styles.button} onPress={() => void forget()}>
                Forget all
              </Button>
            </>
          )}
        </section>
      )}
    </div>
  );
}

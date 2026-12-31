import { queryOptions, useQuery } from "@tanstack/react-query";
import { readJSON } from "../../api/client";
import { FieldGroup, FieldRow } from "../views/FieldInput";
import { failedBefore, RequestState } from "../views/RequestState";
import styles from "../views/Views.module.css";

export const BROWSERS_KEY = ["trusted-browsers"];

export interface TrustedBrowser {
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
export const browsersQuery = queryOptions({
  queryKey: BROWSERS_KEY,
  queryFn: () => readJSON<TwoStepFacts>("/api/v1/session/trusted-browsers"),
  staleTime: 0,
});

/** Preferences, Two-step sign-in: allauth's own pages do the work (reauthentication, codes,
 * the authenticator app), so the actions are plain links that load a server page. */
export default function TwoStep() {
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const facts = useQuery({ ...browsersQuery, retryOnMount: false });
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
  const { two_step_on: on, two_step_required: required } = facts.data;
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
    </div>
  );
}

import { useEffect, useState } from "react";
import {
  queryOptions,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { Button } from "react-aria-components";
import { readJSON, WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { formErrors } from "../../lib/form-errors";
import { useServices } from "../../lib/services";
import { FieldHelp } from "../ui/FieldHelp";
import { RequestState } from "../views/RequestState";
import layout from "../views/MobileRows.module.css";
import styles from "../views/Views.module.css";
import { FieldGroup, FieldRow } from "../views/FieldInput";

interface Range {
  minimum: number | null;
  maximum: number | null;
  floor: number;
  ceiling: number | null;
  /** The server's sentence for a value outside the suggestion (Setting.warning_text). */
  warning: string;
}
interface Limits {
  idle_minutes: number;
  max_hours: number;
  ranges?: Record<string, Range>;
}
const count = (n: number) => n.toLocaleString("en-GB");
/** The hard range refuses (0187); the suggested range only warns (0173). */
function hardLimit(value: string, range?: Range) {
  const n = Number(value);
  if (range && n < range.floor)
    return `Must be at least ${count(range.floor)}.`;
  if (range?.ceiling != null && n > range.ceiling)
    return `Must be at most ${count(range.ceiling)}.`;
}
function outsideSuggestion(value: string, range?: Range) {
  const n = Number(value);
  return (
    value !== "" &&
    range !== undefined &&
    ((range.minimum !== null && n < range.minimum) ||
      (range.maximum !== null && n > range.maximum))
  );
}
const FIELDS = new Set(["idle_minutes", "max_hours"]);
const BROWSERS_KEY = ["trusted-browsers"];
const SESSIONS_KEY = ["own-sessions"];
interface OwnSession {
  id: number;
  label: string;
  ip: string;
  created_at: string;
  last_seen_at: string;
  current: boolean;
}
interface OwnSessions {
  sessions: OwnSession[];
}

interface TrustedBrowsers {
  days: number;
  browsers: TrustedBrowser[];
}
interface TrustedBrowser {
  id: number;
  label: string;
  created_at: string;
  last_used_at: string;
  expires_at: string;
  current: boolean;
}
const day = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { dateStyle: "medium" });

const limitsQuery = queryOptions({
  queryKey: ["session-limits"],
  queryFn: () => readJSON<Limits>("/api/v1/session-limits"),
  staleTime: 0,
});
const browsersQuery = queryOptions({
  queryKey: BROWSERS_KEY,
  queryFn: () => readJSON<TrustedBrowsers>("/api/v1/session/trusted-browsers"),
  staleTime: 0,
});
/** The reads the route loader makes before this page replaces the screen. */
export const queries = (_: unknown, queryClient: QueryClient) => [
  queryClient.prefetchQuery(limitsQuery),
  queryClient.prefetchQuery(browsersQuery),
];

/** Settings, Security (administrators only): when a browser session ends by itself (0123). */
export default function Security() {
  const services = useServices();
  const limits = useQuery(limitsQuery);
  const [idle, setIdle] = useState("");
  const [hours, setHours] = useState("");
  const [errors, setErrors] = useState<Record<string, string[]>>({});
  useEffect(() => {
    if (!limits.data) return;
    setIdle(String(limits.data.idle_minutes));
    setHours(String(limits.data.max_hours));
  }, [limits.data]);
  async function save() {
    const refused: Record<string, string[]> = {};
    for (const [field, value] of [
      ["idle_minutes", idle],
      ["max_hours", hours],
    ] as const) {
      const problem = hardLimit(value, limits.data?.ranges?.[field]);
      if (problem) refused[field] = [problem];
    }
    if (Object.keys(refused).length) {
      setErrors(refused);
      return;
    }
    try {
      const saved = await services.data.write<Limits>(
        "/api/v1/session-limits",
        "PATCH",
        { idle_minutes: Number(idle), max_hours: Number(hours) },
      );
      services.queryClient.setQueryData(["session-limits"], saved);
      setErrors({});
      services.notifications.notify("Security settings saved.");
    } catch (error) {
      if (
        reportError(error, { fields: true }) === "fields" &&
        error instanceof WriteError
      ) {
        const { fields, alert } = formErrors(error.detail, FIELDS);
        setErrors({ ...fields, ...(alert.length ? { alert } : {}) });
      }
    }
  }
  const browsers = useQuery(browsersQuery);
  const queryClient = useQueryClient();
  const sessions = useQuery({
    queryKey: SESSIONS_KEY,
    queryFn: () => readJSON<OwnSessions>("/api/v1/session/sessions"),
    staleTime: 0,
  });
  async function signOut(row: OwnSession) {
    try {
      await services.data.write(`/api/v1/session/sessions/${row.id}`, "DELETE");
      services.notifications.notify(`${row.label} signed out.`);
      await queryClient.invalidateQueries({ queryKey: SESSIONS_KEY });
    } catch (error) {
      reportError(error);
    }
  }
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
  const changed =
    limits.data !== undefined &&
    (idle !== String(limits.data.idle_minutes) ||
      hours !== String(limits.data.max_hours));
  if (!limits.data)
    return (
      <section>
        <div className={styles.sheet}>
          <RequestState
            error={limits.error}
            retry={() => void limits.refetch()}
          />
        </div>
      </section>
    );
  return (
    <section>
      <form
        className={styles.sheet}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <section>
          <div className={styles.groups} data-grid>
            {(
              [
                [
                  "session-idle",
                  "Sign out after inactivity (minutes)",
                  idle,
                  setIdle,
                  "idle_minutes",
                  "",
                ],
                [
                  "session-max",
                  "Longest sign-in (hours)",
                  hours,
                  setHours,
                  "max_hours",
                  "After that, people sign in again with their code.",
                ],
              ] as const
            ).map(([id, label, value, set, field, help]) => {
              const range = limits.data?.ranges?.[field];
              const suggested =
                range?.minimum != null && range.maximum != null
                  ? `Suggested ${range.minimum} to ${range.maximum}. `
                  : "";
              return (
                <div className={styles.column} key={id}>
                  <FieldGroup>
                    <FieldRow label={label} htmlFor={id}>
                      <input
                        id={id}
                        type="number"
                        inputMode="numeric"
                        value={value}
                        aria-invalid={Boolean(errors[field]) || undefined}
                        aria-describedby={`${id}-help`}
                        onChange={(event) => set(event.target.value)}
                      />
                      <FieldHelp
                        id={`${id}-help`}
                        tone={errors[field] ? "error" : "hint"}
                      >
                        {errors[field]?.join(" ") ??
                          `${suggested}${help}`.trim()}
                      </FieldHelp>
                      {!errors[field] && outsideSuggestion(value, range) && (
                        <FieldHelp tone="issue">{range?.warning}</FieldHelp>
                      )}
                    </FieldRow>
                  </FieldGroup>
                </div>
              );
            })}
          </div>
          {errors.alert && <p role="alert">{errors.alert.join(" ")}</p>}
        </section>
        <section>
          <Button
            type="submit"
            className={styles.button}
            data-kind="primary"
            isDisabled={!changed}
          >
            Save
          </Button>
        </section>
      </form>
      <div className={styles.sheet}>
        <section aria-labelledby="own-sessions">
          <h2 id="own-sessions">Sessions</h2>
          {(sessions.data?.sessions ?? []).length === 0 ? (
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
                  {(sessions.data?.sessions ?? []).map((row) => (
                    <tr key={row.id}>
                      <td>
                        <span className="phone-label">Browser</span>
                        {row.label}
                        {row.current && (
                          <span className={styles.muted}> This session</span>
                        )}
                      </td>
                      <td>
                        <span className="phone-label">Address</span>
                        {row.ip}
                      </td>
                      <td>
                        <span className="phone-label">Last seen</span>
                        {day(row.last_seen_at)}
                      </td>
                      <td>
                        <Button
                          className={styles.button}
                          aria-label={`Sign out ${row.label}`}
                          onPress={() => void signOut(row)}
                        >
                          Sign out
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
        <section aria-labelledby="trusted-browsers">
          <h2 id="trusted-browsers">Trusted browsers</h2>
          {browsers.data && (
            <p>
              Browsers you trusted at the code step skip the code for{" "}
              {browsers.data.days} days.
            </p>
          )}
          {(browsers.data?.browsers ?? []).length === 0 ? (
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
                      <th scope="col">Trusted</th>
                      <th scope="col">Last used</th>
                      <th scope="col">
                        <span className={styles.sr}>Forget</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {(browsers.data?.browsers ?? []).map((row) => (
                      <tr key={row.id}>
                        <td>
                          <span className="phone-label">Browser</span>
                          {row.label}
                          {row.current && (
                            <span className={styles.muted}> This browser</span>
                          )}
                        </td>
                        <td>
                          <span className="phone-label">Trusted</span>
                          {day(row.created_at)}
                        </td>
                        <td>
                          <span className="phone-label">Last used</span>
                          {day(row.last_used_at)}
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
      </div>
    </section>
  );
}

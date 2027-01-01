import { useEffect, useState } from "react";
import {
  queryOptions,
  useQuery,
  type QueryClient,
} from "@tanstack/react-query";
import { Button } from "react-aria-components";
import { readJSON, WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import { formErrors } from "../../lib/form-errors";
import { useServices } from "../../lib/services";
import { FieldHelp } from "../ui/FieldHelp";
import { RequestState } from "../views/RequestState";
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
const limitsQuery = queryOptions({
  queryKey: ["session-limits"],
  queryFn: () => readJSON<Limits>("/api/v1/session-limits"),
  staleTime: 0,
});
/** The reads the route loader makes before this page replaces the screen. */
export const queries = (_: unknown, queryClient: QueryClient) => [
  queryClient.prefetchQuery(limitsQuery),
];

/** Settings, Security (administrators only): when a browser session ends by itself (0123). */
export default function Security() {
  const services = useServices();
  const limits = useQuery({ ...limitsQuery, retryOnMount: false });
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
        {
          ...(idle !== String(limits.data?.idle_minutes) && {
            idle_minutes: Number(idle),
          }),
          ...(hours !== String(limits.data?.max_hours) && {
            max_hours: Number(hours),
          }),
        },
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
                  ? `Suggested: ${range.minimum} to ${range.maximum}.`
                  : "";
              const outside = !errors[field] && outsideSuggestion(value, range);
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
                        tone={
                          errors[field] ? "error" : outside ? "issue" : "hint"
                        }
                      >
                        {errors[field]?.join(" ") ??
                          `${outside ? range?.warning : suggested} ${help}`.trim()}
                      </FieldHelp>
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
    </section>
  );
}

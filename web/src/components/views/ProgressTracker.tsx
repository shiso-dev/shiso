import { duration } from "../../lib/units";
import type { Look, RecordData } from "../../lib/view-types";
import { text } from "./Fields";
import { Icon } from "./Icon";
import styles from "./Views.module.css";

/** The step of each word of an operation's status. */
const OPERATION_STEP: Record<string, number> = {
  Queued: 0,
  "Waiting for approval": 1,
  Rejected: 1,
  Running: 2,
  Cancelling: 2,
  Failed: 2,
  Cancelled: 2,
  "Needs attention": 2,
  Succeeded: 3,
};

/** The states of an operation in which its job may run, so its step moves. */
const JOB_RUNS = ["running", "verifying", "canceling"];

/** The words each step of an operation can show: it keeps the room of the widest, so no step moves
 * sideways. */
const OPERATION_WORDS = [
  [],
  ["Approval", "Cancelled", "Rejected"],
  ["Running", "Queued", "Cancelling", "Cancelled", "Failed", "Needs attention"],
  [],
];

export function ProgressTracker({
  value,
  stages,
  compact = false,
  step,
  looks,
  record,
}: {
  value: unknown;
  stages?: string[];
  compact?: boolean;
  /** The current stage by position, for a guided flow whose steps are not operation states. */
  step?: number;
  /** How the model says each value of its own stages looks. */
  looks?: Record<string, Look>;
  /** The record the value is from: an empty `<stage>_at` says that stage never happened. */
  record?: RecordData;
}) {
  const status = text(value);
  // A value that is neither an operation's word nor a declared stage marks no step.
  // A cancelled operation stops where it got to. A queued one waits to run, or for the approval
  // it needs; a list's row does not say which.
  const passed = record?.passed_approval;
  const queued = status === "Queued" && passed === true;
  const own =
    status === "Cancelled" && !passed
      ? 1
      : status === "Queued" && passed !== undefined
        ? passed
          ? 2
          : 1
        : OPERATION_STEP[status];
  const declared = own === undefined ? (stages?.indexOf(status) ?? -1) : -1;
  const current = step ?? own ?? declared;
  const finished =
    step === undefined &&
    (status === "Succeeded" ||
      (declared >= 0 && declared === stages!.length - 1));
  const look = declared >= 0 ? looks?.[status] : undefined;
  const interrupted = [
    "Failed",
    "Cancelled",
    "Needs attention",
    "Rejected",
  ].includes(status);
  // How long the job runs or ran, from the server's clock; null where nobody knows.
  const seconds = own === undefined ? undefined : record?.run_seconds;
  const known = typeof seconds === "number";
  const runs = known && JOB_RUNS.includes(text(record?.state));
  const span = known ? (seconds < 60 ? "under 1 min" : duration(seconds)) : "";
  const all = stages?.length
    ? stages
    : ["Requested", "Approval", "Running", "Finished"];
  const labels = all.filter(
    (label) => label !== "Approval" || !record?.skips_approval,
  );
  return (
    <ol
      className={styles.tracker}
      aria-label="Progress"
      data-compact={compact || undefined}
      data-timed={seconds !== undefined || undefined}
      data-steps={step !== undefined || undefined}
    >
      {labels.map((label, shown) => {
        const index = all.indexOf(label); // also where a step is left out
        const skipped = index !== current && record?.[`${label}_at`] === null;
        const done = (index < current || finished) && !skipped;
        const active = index === current && !done;
        const state = done ? "done" : active ? "current" : "not started";
        const waits = active && (queued || record?.waits_for_turn === true);
        const tone = done
          ? "success"
          : active && !waits
            ? look
              ? look.tone
              : interrupted
                ? status === "Needs attention"
                  ? "warning"
                  : status === "Cancelled"
                    ? "neutral"
                    : "danger"
                : index === 2
                  ? "info"
                  : "warning"
            : "neutral";
        const word =
          active && record?.waits_for_turn === true
            ? "Waiting"
            : waits || (active && (interrupted || status === "Cancelling"))
              ? status
              : (looks?.[label]?.label ?? label);
        // under the word "Running" only the new part
        const time =
          index === current && span
            ? `${runs ? (word === "Running" ? "for" : "Running for") : "Took"} ${span}`
            : "";
        return (
          <li
            key={label}
            data-state={state}
            data-tone={tone}
            data-pulse={(index === current && runs) || undefined}
            // a model's last stage is done and still the current one, so a phone keeps its word
            aria-current={active || index === declared ? "step" : undefined}
            // the style keeps the room of the widest of these, in bold
            data-room={[
              word,
              ...((own !== undefined && OPERATION_WORDS[index]) || []),
            ].join("\n")}
          >
            <span className={styles.trackerDot} aria-hidden="true">
              {step !== undefined && !done && index + 1}
              {(done || (active && step === undefined)) && (
                <Icon
                  name={
                    done
                      ? "check"
                      : waits
                        ? "clock"
                        : look
                          ? look.icon
                          : interrupted
                            ? status === "Needs attention"
                              ? "warning"
                              : "cross"
                            : step !== undefined
                              ? "next"
                              : index === 1
                                ? "approval"
                                : index === 2
                                  ? "running"
                                  : "clock"
                  }
                />
              )}
            </span>
            <span className={styles.trackerLabel}>{word}</span>
            <span className={styles.sr}>{state}</span>
            {time && <span className={styles.trackerTime}>{time}</span>}
            {compact && step === undefined && shown < labels.length - 1 && (
              <span
                className={styles.trackerLine}
                data-line
                aria-hidden="true"
              />
            )}
          </li>
        );
      })}
    </ol>
  );
}

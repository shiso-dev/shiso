import { text } from "./Fields";
import { Icon } from "./Icon";
import styles from "./Views.module.css";

export function ProgressTracker({
  value,
  stages,
  compact = false,
  step,
}: {
  value: unknown;
  stages?: string[];
  compact?: boolean;
  /** The current stage by position, for a guided flow whose steps are not operation states. */
  step?: number;
}) {
  const status = text(value);
  const current =
    step !== undefined
      ? step
      : status === "Queued"
        ? 0
        : status === "Waiting for approval" || status === "Rejected"
          ? 1
          : status === "Succeeded"
            ? 3
            : 2;
  const interrupted = [
    "Failed",
    "Cancelled",
    "Needs attention",
    "Rejected",
  ].includes(status);
  return (
    <ol
      className={styles.tracker}
      aria-label="Progress"
      data-compact={compact || undefined}
      data-steps={step !== undefined || undefined}
    >
      {(stages?.length
        ? stages
        : ["Requested", "Approval", "Running", "Finished"]
      ).map((label, index) => {
        const done =
          index < current || (step === undefined && status === "Succeeded");
        const active = index === current && !done;
        const state = done ? "done" : active ? "current" : "not started";
        const tone = done
          ? "success"
          : active
            ? interrupted
              ? status === "Needs attention"
                ? "warning"
                : "danger"
              : index === 2
                ? "info"
                : "warning"
            : "neutral";
        return (
          <li
            key={label}
            data-state={state}
            data-tone={tone}
            aria-current={active ? "step" : undefined}
          >
            <span className={styles.trackerDot} aria-hidden="true">
              {step !== undefined && !done && index + 1}
              {(done || (active && step === undefined)) && (
                <Icon
                  name={
                    done
                      ? "check"
                      : interrupted
                        ? status === "Needs attention"
                          ? "warning"
                          : "cross"
                        : step !== undefined
                          ? "next"
                          : index === 1
                            ? "approval"
                            : index === 2
                              ? "next"
                              : "clock"
                  }
                />
              )}
            </span>
            <span className={styles.trackerLabel}>
              {active && (interrupted || status === "Cancelling")
                ? status
                : label}
            </span>
            <span className={styles.sr}>{state}</span>
          </li>
        );
      })}
    </ol>
  );
}

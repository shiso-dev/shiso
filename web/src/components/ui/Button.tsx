import { useEffect, useState, type ReactNode } from "react";
import { Button as AriaButton, type ButtonProps } from "react-aria-components";
import { DONE_MS } from "../../lib/limits";
import { Icon } from "../views/Icon";
import { ariaKeyShortcuts, type ShortcutId } from "../../lib/shortcuts";
import styles from "../views/Views.module.css";

export type ButtonKind =
  "primary" | "secondary" | "ghost" | "danger" | "danger-soft" | "link";

type Props = Omit<ButtonProps, "children" | "className" | "isPending"> & {
  kind?: ButtonKind;
  /** A leading Lucide icon (a name from Icon.tsx). */
  icon?: string;
  /** The button is a square with only its icon; `children` is then its accessible name. */
  iconOnly?: boolean;
  /** Working on it: the label stays (so the width does) and a spinner covers it. */
  loading?: boolean;
  /** Finished: the past-tense label with a tick, then back to normal after `DONE_MS` unless
   * `keepDone` is set. */
  done?: boolean;
  doneLabel?: string;
  keepDone?: boolean;
  /** A registered shortcut (lib/shortcuts.ts) that does what this button does: the button gets
   * `aria-keyshortcuts`. `ShortcutButton` adds the tooltip with the keys (kept out of this file
   * so the first screen does not load the tooltip code). */
  shortcut?: ShortcutId;
  children: ReactNode;
};

/** The one button (decision 0130). Every type and state is drawn by the same rules in
 * Views.module.css; this component only sets the attributes those rules read. */
export function Button({
  kind = "secondary",
  icon,
  iconOnly = false,
  loading = false,
  done = false,
  doneLabel,
  keepDone = false,
  shortcut,
  children,
  onPress,
  ...rest
}: Props) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    setShown(done);
    if (!done || keepDone) return;
    const timer = setTimeout(() => setShown(false), DONE_MS);
    return () => clearTimeout(timer);
  }, [done, keepDone]);
  const busy = loading || shown;
  return (
    <AriaButton
      {...rest}
      // react-aria drops aria-keyshortcuts from props, so it is set on the rendered element.
      render={
        shortcut
          ? (props) => (
              <button
                {...props}
                aria-keyshortcuts={ariaKeyShortcuts(shortcut)}
              />
            )
          : undefined
      }
      className={
        iconOnly
          ? styles.iconButton
          : kind === "link"
            ? styles.textButton
            : styles.button
      }
      data-kind={kind}
      data-loading={loading || undefined}
      data-done={shown || undefined}
      isPending={loading}
      onPress={(event) => {
        if (!busy) onPress?.(event);
      }}
    >
      <span className={styles.stack}>
        <span
          className={styles.face}
          data-face="label"
          aria-hidden={shown && doneLabel ? true : undefined}
        >
          {icon && <Icon name={icon} />}
          {iconOnly ? <span className={styles.sr}>{children}</span> : children}
        </span>
        {doneLabel && (
          <span className={styles.face} data-face="done" aria-hidden={!shown}>
            <Icon name="check" />
            {doneLabel}
          </span>
        )}
        {loading && (
          <span className={styles.face} data-face="spinner" aria-hidden="true">
            <Icon name="loader-circle" />
          </span>
        )}
      </span>
    </AriaButton>
  );
}

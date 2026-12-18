import type { ReactNode } from "react";
import { Icon } from "../views/Icon";
import styles from "../views/Views.module.css";

const ICONS = { error: "circle-x", issue: "triangle-alert" } as const;

/** The line under a field (decision 0130): a hint, an error or an issue, with its icon. */
export function FieldHelp({
  tone = "hint",
  id,
  role,
  children,
}: {
  tone?: "hint" | "error" | "issue";
  id?: string;
  role?: "alert";
  children: ReactNode;
}) {
  return (
    <p id={id} role={role} className={styles.fieldHelp} data-tone={tone}>
      {tone !== "hint" && <Icon name={ICONS[tone]} />}
      {children}
    </p>
  );
}

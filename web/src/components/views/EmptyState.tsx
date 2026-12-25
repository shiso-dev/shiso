import type { ReactNode } from "react";
import { Icon } from "./Icon";
import styles from "./Views.module.css";

/** The one empty pattern: a list, card view, grouped list or pane with nothing to show. `match`
 * is for a search or filter that excludes everything, as opposed to nothing existing yet. */
export function EmptyState({
  match = false,
  list,
  children,
}: {
  match?: boolean;
  /** The list that is empty: the sentence is written here, once. */
  list?: { label: string; items?: string; empty?: string };
  children?: ReactNode;
}) {
  return (
    <p className={styles.emptyState} data-match={match || undefined}>
      <Icon name={match ? "search" : "list"} />
      {children ??
        ((!match && list?.empty) ||
          `No ${list?.items ?? list?.label.toLowerCase()} ${match ? "match these filters." : "yet."}`)}
    </p>
  );
}

import { createContext, useContext, type ReactNode } from "react";
import { Icon } from "./Icon";
import styles from "./Views.module.css";

/** Drops the typed words of the list's search; null where none were typed. */
export const ClearSearch = createContext<(() => void) | null>(null);

/** For `ClearSearch`, over the address whose rows are shown and the list's own change of it. */
export const clearerOf = (
  params: URLSearchParams,
  change: (values: Record<string, undefined>) => void,
) =>
  params.get("search")?.trim()
    ? () => {
        change({ search: undefined, search_field: undefined });
        // the button goes with the empty result
        document.getElementById("list-search")?.focus();
      }
    : null;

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
  const clear = useContext(ClearSearch);
  const searched = match && list && clear;
  return (
    <p className={styles.emptyState} data-match={match || undefined}>
      <Icon name={match ? "search" : "list"} />
      {searched
        ? "Nothing matches this search."
        : (children ??
          ((!match && list?.empty) ||
            `No ${list?.items ?? list?.label.toLowerCase()} ${match ? "match these filters." : "yet."}`))}
      {searched && (
        <button type="button" className={styles.textButton} onClick={clear}>
          Clear search
        </button>
      )}
    </p>
  );
}

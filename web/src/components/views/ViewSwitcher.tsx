import { Icon } from "./Icon";
import styles from "./Views.module.css";

const VIEWS = { card: "Cards", list: "List" } as const;
type CollectionViewName = keyof typeof VIEWS;

/** The card and list entries of an action's view_mode, in order: the one place that set is named. */
export const collectionViews = (viewMode: string[] = []) =>
  viewMode.filter((view): view is CollectionViewName =>
    Object.hasOwn(VIEWS, view),
  );

/** The buttons that switch between an action's card and list views (decision 0172). Nothing
 * shows when the action offers fewer than two of them. */
export function ViewSwitcher({
  views,
  value,
  change,
}: {
  views: string[];
  value: string;
  change: (view: CollectionViewName) => void;
}) {
  const offered = collectionViews(views);
  if (offered.length < 2) return null;
  return (
    <div className={styles.viewChoice} role="group" aria-label="View">
      {offered.map((view) => (
        <button
          key={view}
          aria-pressed={view === value}
          aria-label={VIEWS[view]}
          title={VIEWS[view]}
          onClick={() => change(view)}
        >
          <Icon name={view === "card" ? "cards" : "list"} />
        </button>
      ))}
    </div>
  );
}

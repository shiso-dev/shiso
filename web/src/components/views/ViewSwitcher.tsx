import { Icon } from "./Icon";
import {
  collectionViews,
  VIEWS,
  type CollectionViewName,
} from "../../lib/view-data";
import styles from "./Views.module.css";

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
  const offered = Object.keys(VIEWS).filter(
    (view): view is CollectionViewName =>
      collectionViews(views).includes(view as CollectionViewName),
  );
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

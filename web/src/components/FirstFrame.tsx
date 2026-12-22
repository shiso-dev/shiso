import { useServices } from "../lib/services";
import { showsList } from "../lib/navigation";
import { usePageLocation } from "../lib/use-page-location";
import styles from "./Shell.module.css";

/** What the first load shows where the page will be, before its data is in: on a model's list, the
 * empty card the rows will fill, so the data arrives into a frame that is already in place. */
export function FirstFrame() {
  const { navigation } = useServices();
  const location = usePageLocation();
  const view = new URLSearchParams(location.searchStr).get("view");
  const items = navigation.apps.flatMap((app) => app.items);
  const list = items.some(
    (item) =>
      (item.route === location.pathname && showsList(item)) ||
      item.action.child_lists?.some(
        (child) => child.route === location.pathname,
      ),
  );
  return list && (!view || view === "list") ? (
    <div className={styles.firstCard} aria-hidden="true" />
  ) : null;
}

import { useLocation } from "@tanstack/react-router";
import { useServices } from "../lib/services";
import styles from "./Content.module.css";
import { SETTINGS_GROUP } from "../lib/navigation";

export function Placeholder({ title }: { title: string }) {
  const { navigation } = useServices();
  const pathname = useLocation({ select: (location) => location.pathname });
  const item = navigation.apps
    .flatMap((app) => app.items)
    .find(
      (item) =>
        pathname === item.route ||
        (item.route !== "/" && pathname.startsWith(item.route + "/")),
    );
  // A Settings section is named by its tab under the page's one title.
  const inSettings = navigation.apps.some(
    (app) => app.key === SETTINGS_GROUP && item && app.items.includes(item),
  );
  return (
    <section className={styles.sheet}>
      {!inSettings && <h1>{item?.label ?? title}</h1>}
      <p>This page is not built yet.</p>
    </section>
  );
}

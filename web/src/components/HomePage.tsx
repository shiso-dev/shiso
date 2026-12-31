import { Link } from "@tanstack/react-router";
import type { KeyboardEvent } from "react";
import { appsOf, searchOf } from "../lib/navigation";
import { usePrefetch } from "../lib/prefetch";
import { useServices } from "../lib/services";
import { useTyping } from "../lib/shortcuts";
import { EmptyState } from "./views/EmptyState";
import { Icon } from "./views/Icon";
import styles from "./HomePage.module.css";
import shell from "./Shell.module.css";

// The one search box takes over: the browser then writes the typed character into it.
const search = () => {
  document.getElementById("open-search")?.click(); // a phone's box is always open
  document.getElementById("global-search")?.focus();
};

/** The arrow keys move across the grid as it is drawn; Home and End go to the ends. */
function move(event: KeyboardEvent<HTMLAnchorElement>) {
  if (event.altKey) return; // Alt Left is the browser's Back
  const tiles = [
    ...event.currentTarget.closest("ul")!.querySelectorAll("a"),
  ] as HTMLAnchorElement[];
  const at = tiles.indexOf(event.currentTarget);
  const perRow = tiles.filter((t) => t.offsetTop === tiles[0].offsetTop).length;
  const to = {
    ArrowLeft: at - 1,
    ArrowRight: at + 1,
    ArrowUp: at - perRow,
    ArrowDown: at + perRow,
    Home: 0,
    End: tiles.length - 1,
  }[event.key];
  if (to === undefined) return;
  event.preventDefault();
  tiles[to]?.focus();
}

/** Odoo's home menu: one tile for each app the person has. */
export default function HomePage() {
  const { navigation } = useServices();
  const prefetch = usePrefetch();
  const apps = appsOf(navigation.apps);
  useTyping(search);
  return (
    <>
      <h1 className={shell.srOnly}>Home menu</h1>
      {apps.length === 0 && <EmptyState>No apps</EmptyState>}
      <nav aria-label="Apps">
        <ul className={styles.apps}>
          {apps.map((app) => {
            const first = app.items[0];
            return (
              <li key={app.key}>
                <Link
                  to={first.route}
                  {...prefetch.onPath(first.route)}
                  search={() => searchOf(first.action)}
                  className={styles.tile}
                  onKeyDown={move}
                  state={{
                    navigationKind: "menu",
                    pointer: false,
                    breadcrumbs: [{ label: first.label, href: first.route }],
                  }}
                >
                  <Icon name={app.icon ?? "package"} />
                  <span>{app.label}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
    </>
  );
}

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { MenuDropdown, type DropdownItem } from "./MenuDropdown";
import { Icon } from "./views/Icon";
import styles from "./Shell.module.css";

/** One entry of the header: how it is drawn, and what it is when it moves into "More". */
export interface MenuEntry {
  key: string;
  node: ReactNode;
  items: DropdownItem[];
}

const sum = (widths: number[], gap: number) =>
  widths.reduce((total, width) => total + width + gap, -gap);

/** The current app's menus. Those that do not fit move into "More", as in Odoo. Give it the app's
 * key as `key`, so another app is measured afresh. */
export function AppMenus({
  entries,
  moreKey,
}: {
  entries: MenuEntry[];
  moreKey: string;
}) {
  const nav = useRef<HTMLElement>(null);
  // Natural widths of the entries, then of "More", taken while all of them are drawn.
  const widths = useRef<number[] | null>(null);
  const [shown, setShown] = useState<number | null>(null);
  const measure = () => {
    widths.current = null;
    setShown(null);
  };
  const fit = () => {
    const element = nav.current;
    if (!element) return;
    widths.current ??= [...element.children].map(
      (child) => (child as HTMLElement).offsetWidth,
    );
    const all = widths.current.slice(0, -1);
    const more = widths.current[widths.current.length - 1];
    const room = element.clientWidth;
    const gap = parseFloat(getComputedStyle(element).columnGap) || 0;
    // Nothing to measure (jsdom, a hidden tab): show everything.
    let count = all.length;
    if (room && sum(all, gap) > room)
      while (count > 0 && sum([...all.slice(0, count), more], gap) > room)
        count--;
    setShown(count);
  };
  // Before paint, so the first frame is already the fitted one.
  useLayoutEffect(() => {
    if (shown === null) fit();
  });
  useEffect(() => {
    let mounted = true;
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(() => widths.current && fit());
    if (nav.current) observer?.observe(nav.current);
    // Text measured in a fallback font is measured again once the page's font is in.
    if (document.fonts && document.fonts.status !== "loaded")
      void document.fonts.ready.then(() => mounted && measure());
    return () => {
      mounted = false;
      observer?.disconnect();
    };
  }, []);
  const rest = entries.slice(shown ?? entries.length).flatMap((e) => e.items);
  return (
    <nav ref={nav} aria-label="Main menu" className={styles.topMenu}>
      {entries.slice(0, shown ?? entries.length).map((entry) => (
        <div key={entry.key}>{entry.node}</div>
      ))}
      {(shown === null || rest.length > 0) && (
        <div>
          <MenuDropdown
            key={moreKey}
            label="More"
            trigger={
              <>
                More
                <Icon name="caret" />
              </>
            }
            triggerClass={styles.navLink}
            items={rest}
            current={rest.some((item) => item.current)}
          />
        </div>
      )}
    </nav>
  );
}

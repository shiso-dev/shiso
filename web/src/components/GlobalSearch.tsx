import { lazy, Suspense, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ariaKeyShortcuts, useShortcut } from "../lib/shortcuts";
import { Kbd } from "./ui/Kbd";
import { useDismissOutside } from "../lib/use-dismiss-outside";
import type { Menu } from "./CommandMenu";
import { Icon } from "./views/Icon";
import styles from "./Shell.module.css";
import { later } from "../lib/error-routing";

// The menu loads on intent (pointer, focus or the shortcut), not with the first screen.
const CommandMenu = lazy(later(() => import("./CommandMenu")));

/** A button on a wide screen, so it does not stand above the list's own search as a second field;
 * it opens the field over the header. A phone has a row for the field, so it is always there. */
export function GlobalSearch({ phone }: { phone: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const shown = phone || open;
  const wasOpen = useRef(false);
  useLayoutEffect(() => {
    if (phone) return;
    // What was typed last time stays, selected, so new typing replaces it.
    if (open) {
      // the field is already in view, in the header: focusing it must not move the page
      input.current?.focus({ preventScroll: true });
      input.current?.select();
    }
    // Closed with the focus still in the field that is now gone: back to the button.
    else if (wasOpen.current && document.activeElement === document.body)
      button.current?.focus({ preventScroll: true });
    wasOpen.current = open;
  }, [open, phone]);
  const [armed, setArmed] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  useDismissOutside([box, popover], () => setOpen(false), open);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(0);
  // The menu reports its rows here; the field reads them for the keys.
  const menu = useRef<Menu>({ rows: [], choose: () => {} });
  const [count, setCount] = useState(0);
  const rowCount = armed ? count : 0;
  useShortcut("commands", (event) => {
    event.preventDefault();
    // over a window the search would open where nothing can be seen or typed
    if (document.querySelector("[data-window]")) return;
    setArmed(true);
    setOpen(true);
    input.current?.focus({ preventScroll: true });
  });
  return (
    <div
      className={styles.search}
      ref={box}
      onPointerEnter={() => setArmed(true)}
    >
      {!phone && (
        <button
          id="open-search"
          ref={button}
          type="button"
          className={styles.searchButton}
          aria-label="Search"
          aria-expanded={open}
          aria-keyshortcuts={ariaKeyShortcuts("commands")}
          onFocus={() => setArmed(true)}
          // At once, so a character typed on the home page lands in the field.
          onClick={() => flushSync(() => setOpen(true))}
        >
          <Icon name="search" />
          <Kbd id="commands" />
        </button>
      )}
      {shown && (
        <div className={styles.searchField}>
          <label className={styles.srOnly} htmlFor="global-search">
            Search projects, servers and everything else
          </label>
          <input
            id="global-search"
            ref={input}
            type="search"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={rowCount > 0}
            aria-keyshortcuts={ariaKeyShortcuts("commands")}
            aria-controls={rowCount > 0 ? "global-results" : undefined}
            aria-activedescendant={
              rowCount > 0
                ? `global-hit-${Math.min(selected, rowCount - 1)}`
                : undefined
            }
            placeholder="Search projects, servers and more"
            value={query}
            onFocus={() => {
              setArmed(true);
              setOpen(true);
            }}
            onClick={() => setOpen(true)}
            onChange={(event) => {
              setQuery(event.target.value);
              setSelected(0);
              setOpen(true);
            }}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                setOpen(false);
                input.current?.focus({ preventScroll: true });
              }
              if (["ArrowDown", "ArrowUp"].includes(event.key)) {
                event.preventDefault();
                setOpen(true);
                setSelected((value) =>
                  Math.max(
                    0,
                    Math.min(
                      rowCount - 1,
                      value + (event.key === "ArrowDown" ? 1 : -1),
                    ),
                  ),
                );
              }
              if (open && ["Home", "End"].includes(event.key) && !query) {
                event.preventDefault();
                setSelected(event.key === "Home" ? 0 : rowCount - 1);
              }
              const row = menu.current.rows[Math.min(selected, rowCount - 1)];
              if (event.key === "Enter" && open && row) {
                event.preventDefault();
                menu.current.choose(row);
              }
            }}
          />
        </div>
      )}
      {armed && (
        <Suspense fallback={null}>
          <CommandMenu
            open={open}
            setOpen={setOpen}
            query={query}
            setQuery={setQuery}
            selected={selected}
            setSelected={setSelected}
            input={input}
            box={box}
            popover={popover}
            menu={menu}
            setCount={setCount}
          />
        </Suspense>
      )}
    </div>
  );
}

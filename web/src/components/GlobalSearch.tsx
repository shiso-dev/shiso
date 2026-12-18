import { lazy, Suspense, useRef, useState } from "react";
import { ariaKeyShortcuts, useShortcut } from "../lib/shortcuts";
import { Kbd } from "./ui/Kbd";
import { useDismissOutside } from "../lib/use-dismiss-outside";
import type { Menu } from "./CommandMenu";
import styles from "./Shell.module.css";

// The menu loads on intent (pointer, focus or the shortcut), not with the first screen.
const CommandMenu = lazy(() => import("./CommandMenu"));

export function GlobalSearch() {
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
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
    setArmed(true);
    setOpen(true);
    input.current?.focus();
  });
  return (
    <div
      className={styles.search}
      ref={box}
      onPointerEnter={() => setArmed(true)}
    >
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
            input.current?.focus();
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
      <span className={styles.searchHint}>
        <Kbd id="commands" />
      </span>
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
            popover={popover}
            menu={menu}
            setCount={setCount}
          />
        </Suspense>
      )}
    </div>
  );
}

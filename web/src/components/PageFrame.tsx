import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Link, useNavigate } from "@tanstack/react-router";
import { addressOf, breadcrumbTrail, type Crumb } from "../lib/navigation";
import { Icon } from "./views/Icon";
import { usePrefetch } from "../lib/prefetch";
import { MenuDropdown } from "./MenuDropdown";
import styles from "./Shell.module.css";

/** A head button gives way to another at its place (Discard to the record's buttons, Save to Edit):
 * the second press of a double click must not reach that one. A native listener, because what the
 * head holds is portaled in and no React handler of the frame sees it; keys press with detail 0. */
function onlyFirstPress(event: MouseEvent) {
  if (event.detail > 1) event.stopPropagation();
}

type Slot = "actions" | "bar" | "buttons" | "create" | "pager" | "tracker";
const FrameContext = createContext<
  | ({
      placeFrame: (host: HTMLDivElement | null) => void;
      folded: boolean;
      fold: (title: string | null) => void;
    } & Record<Slot, HTMLElement | null>)
  | null
>(null);

/** The same record frame serves ordinary pages and the workspace's content column. */
export function PageFrame({
  trail,
  heading = null,
  creates = false,
  ghostBar = false,
  children,
}: {
  trail: Crumb[];
  /** The title a list page shows from the first frame, before the page names itself. */
  heading?: string | null;
  /** The model offers New, shown or not, so the title keeps the same place. */
  creates?: boolean;
  /** A model list's bar is on its way: its row holds the search box's shape meanwhile. */
  ghostBar?: boolean;
  children: ReactNode;
}) {
  const prefetch = usePrefetch();
  const navigate = useNavigate();
  const [host, placeFrame] = useState<HTMLDivElement | null>(null);
  const [actions, setActions] = useState<HTMLElement | null>(null);
  const [buttons, setButtons] = useState<HTMLElement | null>(null);
  // the same listener is added once, however often React hands the node over
  const setRecordButtons = useCallback((node: HTMLElement | null) => {
    node?.addEventListener("click", onlyFirstPress, true);
    setButtons(node);
  }, []);
  const [bar, setBar] = useState<HTMLElement | null>(null);
  const [create, setCreate] = useState<HTMLElement | null>(null);
  const [tracker, setTracker] = useState<HTMLElement | null>(null);
  const [pager, setPager] = useState<HTMLElement | null>(null);
  const [named, fold] = useState<string | null>(null);
  const title = named ?? heading;
  // A list's title row replaces its current crumb, whatever the trail length: the parent crumbs
  // are small links above the title, in its row (decision 0128), so the page is named once.
  const folded = title !== null;
  const parents = trail.slice(0, -1);
  const last = parents.at(-1);
  const back = (crumb: Crumb) => ({
    ...addressOf(crumb.href),
    state: {
      navigationKind: "breadcrumb" as const,
      pointer: false,
      recordTrail: crumb.recordTrail,
      breadcrumbs: breadcrumbTrail(trail, crumb),
    },
  });
  // The step before is a small link above the name; older ones are behind the dots, as in Odoo.
  const parentLinks = last && (
    <ol className={styles.parents}>
      {parents.length > 1 && (
        <li>
          <MenuDropdown
            label="Earlier pages"
            trigger={<span aria-hidden="true">…</span>}
            triggerClass={styles.earlier}
            items={parents.slice(0, -1).map((crumb) => ({
              key: crumb.href,
              label: crumb.label,
              onAction: () => void navigate(back(crumb)),
            }))}
          />
          <Icon name="next" />
        </li>
      )}
      <li>
        <Link
          {...back(last)}
          {...prefetch.onPath(last.href)}
          // Only the name below is the current page, also when its address starts with this one.
          activeOptions={{ exact: true }}
        >
          <span>{last.label}</span>
        </Link>
      </li>
    </ol>
  );
  // A list's bar and a record's top line stay in view while the page scrolls, and what sticks or
  // is scrolled to below them stops right under them.
  const panel = useRef<HTMLDivElement>(null);
  const listBar = folded;
  const framed = trail.length > 0;
  useLayoutEffect(() => {
    const element = panel.current;
    if (!element?.closest("main")) return;
    const root = document.documentElement;
    const header = document.querySelector("header");
    const measure = () => {
      // A record's line that takes more than a fifth of the screen scrolls away with it.
      const tall = !listBar && element.offsetHeight > window.innerHeight / 5;
      element.toggleAttribute("data-tall", tall);
      // a list's bar, or a record's line: CSS knows which of the two the page has
      root.style.setProperty(
        listBar ? "--bar-height" : "--record-line",
        `${tall ? 0 : element.offsetHeight}px`,
      );
      // on a phone the header wraps and is taller than its token
      if (header)
        root.style.setProperty("--header-height", `${header.offsetHeight}px`);
    };
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(element, { box: "border-box" }); // its padding counts
    if (header) watch.observe(header);
    window.addEventListener("resize", measure); // "too tall" depends on the height
    return () => {
      window.removeEventListener("resize", measure);
      watch.disconnect();
      root.style.removeProperty("--bar-height");
      root.style.removeProperty("--record-line");
      root.style.removeProperty("--header-height");
    };
  }, [listBar, framed, host]);
  // A list is one row: "New, title, gear", the search in the middle, pager and view switch at the
  // end. A record is two: "New, its name under its parent, gear, pager" over "buttons, tracker".
  const frame =
    trail.length > 0 ? (
      <div
        className={styles.controlPanel}
        data-page-frame
        data-list={listBar || undefined}
        ref={panel}
      >
        {folded ? (
          <>
            <div className={styles.pageTitle}>
              <div
                id="record-buttons"
                className={styles.titleButtons}
                data-new={creates ? "New" : undefined}
                ref={setButtons}
              />
              <div className={styles.titleStack}>
                {parents.length > 0 && (
                  <nav aria-label="Breadcrumb" className={styles.titleParents}>
                    {parentLinks}
                  </nav>
                )}
                {/* The gear follows the name, however long the parent above them is. */}
                <div
                  className={parents.length ? styles.current : styles.titleLine}
                >
                  <h1 className={styles.crumbTitle} title={title ?? undefined}>
                    {title}
                  </h1>
                  <span
                    id="record-actions"
                    className={parents.length ? styles.crumbActions : undefined}
                    ref={setActions}
                  />
                </div>
              </div>
            </div>
            <div
              id="record-bar"
              data-bar-host=""
              className={styles.panelBar}
              data-ghost={ghostBar || undefined}
              ref={setBar}
            />
          </>
        ) : (
          <>
            <div className={styles.panelTop}>
              <div
                id="record-create"
                className={styles.recordCreate}
                data-new={creates ? "New" : undefined}
                ref={setCreate}
              />
              <nav aria-label="Breadcrumb" className={styles.crumbs}>
                {parentLinks}
                <div className={styles.current}>
                  <span aria-current="page" title={trail.at(-1)!.label}>
                    {trail.at(-1)!.label}
                  </span>
                  <span className={styles.crumbActions}>
                    <span id="record-actions" ref={setActions} />
                  </span>
                </div>
              </nav>
              <div
                id="record-pager"
                className={styles.recordPager}
                ref={setPager}
              />
            </div>
            <div className={styles.panelBottom} data-panel-bottom>
              <div
                id="record-buttons"
                className={styles.recordButtons}
                ref={setRecordButtons}
              />
              <div
                id="record-tracker"
                className={styles.recordTracker}
                ref={setTracker}
              />
            </div>
          </>
        )}
      </div>
    ) : null;
  return (
    <FrameContext.Provider
      value={{
        placeFrame,
        actions,
        buttons,
        bar,
        create,
        tracker,
        pager,
        folded,
        fold,
      }}
    >
      {host ? createPortal(frame, host) : frame}
      {children}
    </FrameContext.Provider>
  );
}

export function useFramePlacement() {
  return useContext(FrameContext)?.placeFrame;
}
export function useRecordFrameHost(slot: Slot) {
  const frame = useContext(FrameContext);
  return frame ? frame[slot] : document.getElementById(`record-${slot}`);
}
/** On a list whose trail is only itself, the title row (with the list's own label, which may be
 * a role's wording) replaces the breadcrumb row. `null` leaves the breadcrumb. */
/** Set below a page that names itself once for all its tabs (Settings): the tabs' pages then leave
 * the title alone, whichever of them loads last. */
export const TitleOwned = createContext(false);
export function useFoldedTitle(title: string | null) {
  const fold = useContext(FrameContext)?.fold;
  const owned = useContext(TitleOwned);
  // Before paint: the control panel changes shape with the title, so it must not do it afterwards.
  useLayoutEffect(() => {
    if (!fold || title === null || owned) return;
    fold(title);
    return () => fold(null);
  }, [fold, title, owned]);
}
export function useIsFolded() {
  return useContext(FrameContext)?.folded ?? false;
}

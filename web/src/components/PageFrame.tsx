import {
  createContext,
  useContext,
  useLayoutEffect,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Link } from "@tanstack/react-router";
import { addressOf, breadcrumbTrail, type Crumb } from "../lib/navigation";
import { Icon } from "./views/Icon";
import { usePrefetch } from "../lib/prefetch";
import styles from "./Shell.module.css";

type Slot =
  "actions" | "bar" | "buttons" | "create" | "pager" | "save" | "tracker";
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
  newLabel,
  ghostBar = false,
  barRow = true,
  children,
}: {
  trail: Crumb[];
  /** The title a list page shows from the first frame, before the page names itself. */
  heading?: string | null;
  /** The model offers New, shown or not, so the title keeps the same place. */
  creates?: boolean;
  /** The list's New button, worded, so its place is kept at the button's own width. */
  newLabel?: string;
  /** A model list's bar is on its way: its row holds the search box's shape meanwhile. */
  ghostBar?: boolean;
  /** False where the page keeps its list bar below something of its own (Settings' tabs). */
  barRow?: boolean;
  children: ReactNode;
}) {
  const prefetch = usePrefetch();
  const [host, placeFrame] = useState<HTMLDivElement | null>(null);
  const [actions, setActions] = useState<HTMLElement | null>(null);
  const [buttons, setButtons] = useState<HTMLElement | null>(null);
  const [bar, setBar] = useState<HTMLElement | null>(null);
  const [create, setCreate] = useState<HTMLElement | null>(null);
  const [tracker, setTracker] = useState<HTMLElement | null>(null);
  const [pager, setPager] = useState<HTMLElement | null>(null);
  const [save, setSave] = useState<HTMLElement | null>(null);
  const [named, fold] = useState<string | null>(null);
  const title = named ?? heading;
  // A list's title row replaces its current crumb, whatever the trail length: the parent crumbs
  // are small links above the title, in its row (decision 0128), so the page is named once.
  const folded = title !== null;
  const parents = trail.slice(0, -1);
  const parentLinks = (
    <ol className={styles.parents}>
      {parents.map((crumb, index) => (
        <li key={crumb.href}>
          {index > 0 && <Icon name="next" />}
          <Link
            {...addressOf(crumb.href)}
            {...prefetch.onPath(crumb.href)}
            state={{
              navigationKind: "breadcrumb",
              pointer: false,
              recordTrail: crumb.recordTrail,
              breadcrumbs: breadcrumbTrail(trail, crumb),
            }}
          >
            {crumb.label}
          </Link>
        </li>
      ))}
    </ol>
  );
  // Decision 0119: a list is "buttons, title, gear"; a record is two rows, "New, one-line
  // breadcrumb, gear, pager" over "record buttons, step tracker".
  const frame =
    trail.length > 0 ? (
      <div
        className={styles.controlPanel}
        data-page-frame
        data-single-row={barRow ? undefined : ""}
      >
        {folded ? (
          <>
            <div className={styles.pageTitle}>
              <div
                id="record-buttons"
                className={styles.titleButtons}
                data-new={newLabel}
                ref={setButtons}
              />
              <div className={styles.titleStack}>
                {parents.length > 0 && (
                  <nav aria-label="Breadcrumb" className={styles.titleParents}>
                    {parentLinks}
                  </nav>
                )}
                <h1 className={styles.crumbTitle}>{title}</h1>
              </div>
              <span id="record-actions" ref={setActions} />
            </div>
            {/* A list's second row: search, pager and view switch, on the page background. */}
            {barRow && (
              <div
                id="record-bar"
                data-bar-host=""
                className={styles.panelBar}
                data-ghost={ghostBar || undefined}
                ref={setBar}
              />
            )}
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
                {parents.length > 0 && <Icon name="next" />}
                <div className={styles.current}>
                  <span aria-current="page">{trail.at(-1)!.label}</span>
                  <span
                    id="record-actions"
                    className={styles.crumbActions}
                    ref={setActions}
                  />
                </div>
              </nav>
              <div
                id="record-save"
                className={styles.recordSave}
                ref={setSave}
              />
              <div
                id="record-pager"
                className={styles.recordPager}
                ref={setPager}
              />
            </div>
            <div className={styles.panelBottom}>
              <div
                id="record-buttons"
                className={styles.recordButtons}
                ref={setButtons}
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
        save,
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
/** Where a list's bar goes when its page keeps it below something of its own (Settings' tabs). */
export const BarHost = createContext<HTMLElement | null>(null);
export function useRecordFrameHost(slot: Slot) {
  const frame = useContext(FrameContext);
  const own = useContext(BarHost);
  if (slot === "bar" && own) return own;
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

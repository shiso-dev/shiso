import { createPortal } from "react-dom";
import { useFramePlacement, useRecordFrameHost } from "../PageFrame";
import styles from "./Skeleton.module.css";
import views from "./Views.module.css";
import layout from "./Layouts.module.css";

export type SkeletonShape =
  "list" | "grouped" | "form" | "cards" | "workspace" | "attention";

/** The skeleton for a model page: a record (form or workspace), or its list (cards or rows). */
export function pageShape(id: string, view: string | null): SkeletonShape {
  if (id) return view === "workspace" ? "workspace" : "form";
  return view === "card" ? "cards" : "list";
}

const times = (count: number) => Array.from({ length: count }, (_, i) => i);
const Bar = ({ wide = false }: { wide?: boolean }) => (
  <span className={styles.bar} data-wide={wide || undefined} />
);
const Rows = ({ count }: { count: number }) =>
  times(count).map((row) => (
    <div className={styles.row} key={row}>
      <Bar wide />
      <Bar />
      <Bar />
    </div>
  ));
const Toolbar = () => (
  <div className={`${views.toolbar} ${styles.toolbar}`}>
    <span className={styles.search} />
  </div>
);
/** The record frame's buttons row (Edit, actions) fills in with the data: hold its height in the
 * frame itself, where the buttons will be, so the page below does not drop when they arrive. */
function ButtonsSlot() {
  const host = useRecordFrameHost("buttons");
  return host
    ? createPortal(<span className={styles.buttonRow} />, host)
    : null;
}
const Fields = ({ count }: { count: number }) => (
  <dl className={views.kv}>
    {times(count).map((field) => (
      <div className={styles.field} key={field}>
        <dt>
          <Bar />
        </dt>
        <dd>
          <span className={styles.control} />
        </dd>
      </div>
    ))}
  </dl>
);
const Form = () => (
  <div className={views.sheet}>
    <div className={views.groups}>
      <Fields count={4} />
      <Fields count={4} />
    </div>
  </div>
);

/** The workspace carries the page frame in its content column (as WorkspaceView does), so the
 * pane sits at the top of the page both while loading and after. */
function WorkspaceSkeleton({ buttons }: { buttons: boolean }) {
  const placeFrame = useFramePlacement();
  return (
    <div className={layout.workspace}>
      <div className={layout.pane}>
        <span className={styles.search} />
        {times(2).map((group) => (
          <div key={group}>
            <div className={styles.groupHead}>
              <Bar />
            </div>
            <Rows count={2} />
          </div>
        ))}
      </div>
      <div className={layout.workspaceContent}>
        <div ref={placeFrame} />
        {buttons && <ButtonsSlot />}
        <Form />
      </div>
    </div>
  );
}

/** What a page looks like while it loads: one skeleton per view type, laid out with the same
 * classes, insets and heights as the loaded page so nothing shifts when it arrives (feature 1). */
export function Skeleton({
  shape,
  buttons = false,
}: {
  shape: SkeletonShape;
  /** A record page: hold the frame's buttons row. */
  buttons?: boolean;
}) {
  return (
    <div data-skeleton={shape} className={styles.skeleton}>
      <p role="status" className={views.sr}>
        Loading
      </p>
      <div aria-hidden="true">
        {shape === "list" && (
          <div className={views.card}>
            <Toolbar />
            <Rows count={6} />
          </div>
        )}
        {shape === "grouped" && (
          <div className={views.card}>
            <Toolbar />
            {times(2).map((group) => (
              <div key={group} className={styles.group}>
                <div className={styles.groupHead}>
                  <Bar />
                </div>
                <Rows count={2} />
              </div>
            ))}
          </div>
        )}
        {shape === "form" && (
          <>
            {buttons && <ButtonsSlot />}
            <Form />
          </>
        )}
        {shape === "cards" && (
          <>
            <Toolbar />
            <ul className={layout.cards}>
              {times(6).map((card) => (
                <li key={card} className={styles.card}>
                  <Bar wide />
                  <Bar />
                  <Bar />
                </li>
              ))}
            </ul>
          </>
        )}
        {shape === "workspace" && <WorkspaceSkeleton buttons={buttons} />}
        {shape === "attention" && (
          <div className={views.card}>
            {times(5).map((row) => (
              <div className={styles.attention} key={row}>
                <Bar wide />
                <Bar />
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

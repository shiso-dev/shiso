import { useLayoutEffect, useRef, type ReactNode } from "react";
import styles from "./KeptHeight.module.css";

/** Stands where content is still on its way: `KeptHeight` keeps its height while it is there. */
export const Pending = () => <span data-pending hidden />;

/** Tabs that keep the height of what stood there until the next content has come, or its error,
 * so that the page does not shrink and jump meanwhile (as `lib/redraw` does for Edit and Save).
 * The height is noted each time the content settles, however the tab was changed. */
export function KeptHeight({ children }: { children: ReactNode }) {
  const section = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const element = section.current!;
    const watch = new ResizeObserver(() => {
      if (!element.querySelector("[data-pending]")) {
        // to the fraction: `offsetHeight` rounds, and what follows would move by the rest
        const { height } = element.getBoundingClientRect();
        element.style.setProperty("--held", `${height}px`);
      }
    });
    watch.observe(element);
    return () => watch.disconnect();
  }, []);
  return (
    <section ref={section} className={styles.kept}>
      {children}
    </section>
  );
}

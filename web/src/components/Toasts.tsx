import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Icon } from "./views/Icon";
import viewStyles from "./views/Views.module.css";
import styles from "./Toasts.module.css";

import {
  announce,
  dismiss,
  undoToast,
  subscribe,
  getNotifications,
  type Toast,
} from "../lib/notifications";
import { TOAST_MS } from "../lib/limits";
import { useSwipeDismiss } from "../lib/swipe";
import { RecordLink } from "./views/RecordLink";
import { useShortcut } from "../lib/shortcuts";
export { notify, notifyStatus, announce } from "../lib/notifications";
function ToastItem({ item }: { item: Toast }) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const total = item.undo?.ms ?? TOAST_MS;
  const remaining = useRef(total);
  const paused = hovered || focused;
  const swipe = useSwipeDismiss<HTMLLIElement>({
    axis: "x",
    onDismiss: () => dismiss(item.id),
  });
  useEffect(() => {
    if (paused || item.kind === "error") return;
    const start = performance.now();
    const timer = window.setTimeout(() => dismiss(item.id), remaining.current);
    return () => {
      window.clearTimeout(timer);
      remaining.current = Math.max(
        0,
        remaining.current - (performance.now() - start),
      );
    };
  }, [paused, item.id, item.kind]);
  return (
    <li
      ref={swipe.ref}
      onPointerDown={swipe.onPointerDown}
      // A used link has done the message's work; the focus it keeps would stop the clock.
      onClick={(event) => {
        if ((event.target as Element).closest("a")) dismiss(item.id);
      }}
      className={styles.toast}
      data-kind={item.kind}
      // not data-tone, which would colour all the text
      data-look={item.look?.tone}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocusCapture={() => setFocused(true)}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget))
          setFocused(false);
      }}
    >
      <Icon
        name={
          item.look?.icon ?? (item.kind === "success" ? "check" : "warning")
        }
      />
      <span>{item.message}</span>
      {item.link && (
        <RecordLink to={item.link.to} label={item.link.label}>
          {item.link.words}
        </RecordLink>
      )}
      {item.undo && (
        <button
          type="button"
          className={`${viewStyles.textButton} ${styles.undo}`}
          onClick={() => undoToast(item.id)}
        >
          Undo
        </button>
      )}
      <button
        type="button"
        className={`${viewStyles.iconButton} ${styles.dismiss}`}
        aria-label={`Dismiss: ${item.message}`}
        onClick={() => dismiss(item.id)}
      >
        <Icon name="cross" />
      </button>
      {item.kind !== "error" && (
        <span
          aria-hidden="true"
          className={styles.countdown}
          style={{
            animationPlayState: paused ? "paused" : "running",
            animationDuration: `${total}ms`,
          }}
        />
      )}
    </li>
  );
}
export function Toasts({ page = "" }: { page?: string }) {
  const current = useSyncExternalStore(subscribe, getNotifications);
  useEffect(() => {
    if (page) announce(page);
  }, [page]);
  // F6 goes through the messages, the newest first, and then back; also from a window, which
  // keeps Tab to itself
  const stack = useRef<HTMLOListElement>(null);
  const from = useRef<Element | null>(null);
  useShortcut("messages", (event) => {
    const controls = [...(stack.current?.children ?? [])]
      .reverse()
      .flatMap((item) => [...item.querySelectorAll<HTMLElement>("a, button")]);
    if (!controls.length) return;
    event.preventDefault();
    const at = controls.indexOf(document.activeElement as HTMLElement);
    if (at < 0) from.current = document.activeElement;
    (controls[at + 1] ?? (from.current as HTMLElement | null))?.focus();
  });
  return (
    // the top layer: react-aria does not close a window or a popover for a press here, and does
    // not hide it from a screen reader while a window is open
    <div
      data-live-announcer="true"
      data-react-aria-top-layer="true"
      role="region"
      aria-label="Notifications"
    >
      <div
        className={styles.sr}
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        <span key={current.polite.id}>{current.polite.message}</span>
      </div>
      <div
        className={styles.sr}
        role={current.error.message ? "alert" : undefined}
        aria-live="assertive"
        aria-atomic="true"
      >
        <span key={current.error.id}>{current.error.message}</span>
      </div>
      <ol
        ref={stack}
        className={styles.stack}
        aria-label="Notifications"
        // the text box or the selection keeps what it had
        onMouseDown={(event) => event.preventDefault()}
      >
        {current.items.map((item) => (
          <ToastItem key={item.id} item={item} />
        ))}
      </ol>
    </div>
  );
}

import { useRef, type PointerEvent as ReactPointerEvent } from "react";

/** A swipe dismisses when it travels far enough, or is a quick flick over a short distance. */
export const SWIPE_FRACTION = 0.4;
export const SWIPE_MIN_PX = 24;
export const SWIPE_FLICK_PX_PER_MS = 0.5;

export function swipeOutcome(
  distance: number,
  velocity: number,
  size: number,
): "dismiss" | "back" {
  if (distance >= size * SWIPE_FRACTION) return "dismiss";
  if (distance >= SWIPE_MIN_PX && velocity >= SWIPE_FLICK_PX_PER_MS)
    return "dismiss";
  return "back";
}

const DISMISS_SETTLE_MS = 150;
const INTERACTIVE =
  'input, textarea, select, button, a, [role="combobox"], [contenteditable]';

/** Swipe to dismiss (feature 10), with pointer events. The element follows the finger along
 * `axis` ("y" only downward, "x" either way), springs back under the threshold, and `onDismiss`
 * decides: a dialog with unsaved changes passes its guarded close, which may decline.
 * `from` limits where it starts (a dialog header, so the body can scroll). `touchOnly` leaves a mouse alone (text selection in a dialog). */
export function useSwipeDismiss<T extends HTMLElement>({
  axis,
  enabled = true,
  touchOnly = false,
  from,
  onDismiss,
}: {
  axis: "x" | "y";
  enabled?: boolean;
  touchOnly?: boolean;
  /** Only a press that starts inside an element matching this selector begins a swipe. */
  from?: string;
  onDismiss: () => void;
}) {
  const element = useRef<T>(null);
  function onPointerDown(event: ReactPointerEvent<T>) {
    const node = element.current;
    if (!enabled || !node || event.button > 0) return;
    if (touchOnly && event.pointerType === "mouse") return;
    const target = event.target as Element;
    if (target.closest(INTERACTIVE)) return;
    if (from && !target.closest(from)) return;
    if (axis === "y" && node.scrollTop > 0) return;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const read = (e: PointerEvent) => (axis === "x" ? e.clientX : e.clientY);
    const start = read(event.nativeEvent);
    let samples = [{ at: event.timeStamp, value: start }];
    let moved = 0;
    const move = (e: PointerEvent) => {
      moved = read(e) - start;
      if (axis === "y") moved = Math.max(0, moved);
      samples = [...samples.slice(-2), { at: e.timeStamp, value: read(e) }];
      node.style.transition = "none";
      node.style.transform =
        axis === "x" ? `translateX(${moved}px)` : `translateY(${moved}px)`;
    };
    const end = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      const first = samples[0];
      const last = samples[samples.length - 1];
      const velocity =
        last.at > first.at
          ? Math.abs(last.value - first.value) / (last.at - first.at)
          : 0;
      const size = axis === "x" ? node.offsetWidth : node.offsetHeight;
      const outcome = swipeOutcome(Math.abs(moved), velocity, size);
      // Back to rest with an ease unless motion is reduced. A dismissed element is gone by
      // then; one a guard kept (unsaved changes, decision 0122) returns.
      const rest = () => {
        node.style.transition = reduced
          ? "none"
          : "transform var(--motion-ui) var(--ease-out)";
        node.style.transform = "";
      };
      if (outcome === "dismiss") {
        onDismiss();
        setTimeout(rest, DISMISS_SETTLE_MS);
      } else rest();
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }
  return { ref: element, onPointerDown };
}

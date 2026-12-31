import { useLayoutEffect, type RefObject } from "react";

/** The lower edge of what stays stuck at the top: the header, and a record's title rows. */
function stuck() {
  // the first of each: an entry of the history has a `header` of its own
  return Math.max(
    0,
    ...["header", "[data-page-frame]"].map(
      (part) =>
        document.querySelector(part)?.getBoundingClientRect().bottom ?? 0,
    ),
  );
}

/** Keep `list` directly at `field`, above or below, wherever there is more room, within the window.
 * react-aria's own placing puts it over the header when the page has moved. */
export function useListAtField(
  field: RefObject<HTMLElement | null>,
  list: HTMLElement | null,
) {
  useLayoutEffect(() => {
    if (!list) return;
    const place = () => {
      const box = field.current!.getBoundingClientRect();
      const view = window.visualViewport;
      const end = view ? view.offsetTop + view.height : window.innerHeight;
      const above = box.top - stuck();
      const below = end - box.bottom;
      const down = below >= above;
      const at = {
        top: down ? `${box.bottom}px` : "auto",
        bottom: down
          ? "auto"
          : `${document.documentElement.clientHeight - box.top}px`,
        left: `${box.left}px`,
        room: `${down ? below : above}px`,
      };
      for (const [name, value] of Object.entries(at))
        list.style.setProperty(`--names-${name}`, value);
    };
    place();
    // any scroller: the page, or the card of a history that stands beside the form
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    window.visualViewport?.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
      window.visualViewport?.removeEventListener("resize", place);
    };
  });
}

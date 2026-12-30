/** Edit, Discard and Save draw the record's sheet anew. What the person looks at stays where it is
 * on the screen (`test_envlists_place_e2e`). Two things would move it. A table has no rows in its
 * first commit, so the page would be short for a moment and the browser would jump to its top: the
 * page keeps its length until the new sheet is drawn. And what stands above may change its height:
 * the same words are scrolled back to where they were. The browser's own scroll anchoring is off
 * meanwhile: it moves the page by what it sees in the half drawn sheet. */

/** A row or a name in the record, and a note's box: each where it first stands in sight. With
 * none of them in sight, the record's lower edge keeps what follows it in place. */
const MARKED = ["dt, label, tbody tr a, h2, h3", "textarea"];
const SHEET = "[data-record-sheet]";
const words = (element: HTMLElement) =>
  element.tagName === "TEXTAREA" || element.tagName === "ARTICLE"
    ? element.tagName
    : (element.textContent ?? "").replace(/[*:]/g, "").trim();
const all = (selector: string) =>
  [...document.querySelectorAll<HTMLElement>(`main :is(${selector})`)].filter(
    (element) => !element.closest("[data-page-frame]"),
  );

type Mark = {
  selector: string;
  words: string;
  top: number;
  /** `top` is where the lower edge stood. */
  lower?: boolean;
};
let marks: Mark[] = [];
let focusEdit = false;

export function holdPage() {
  focusEdit = false;
  const line =
    document.querySelector("[data-page-frame]")?.getBoundingClientRect()
      .bottom ?? 0;
  marks = MARKED.flatMap((selector) => {
    for (const element of all(selector)) {
      const { top, bottom, width } = element.getBoundingClientRect();
      const seen =
        selector === "textarea"
          ? bottom > line && top < window.innerHeight
          : top >= line && bottom <= window.innerHeight;
      if (width && seen && words(element))
        return [{ selector, words: words(element), top }];
    }
    return [];
  });
  const sheet = all(SHEET)[0];
  const end = sheet?.getBoundingClientRect().bottom;
  if (!marks.length && sheet && end < window.innerHeight)
    marks = [{ selector: SHEET, words: words(sheet), top: end, lower: true }];
  document.body.style.minHeight = `${document.body.offsetHeight}px`;
  document.documentElement.style.overflowAnchor = "none";
}

/** Scroll what holds `element` until it stands `top` below the window's top edge again. */
export function scrollBack(element: HTMLElement, top: number) {
  const off = () => element.getBoundingClientRect().top - top;
  for (let held = element.parentElement; held; held = held.parentElement)
    if (/auto|scroll/.test(getComputedStyle(held).overflowY))
      held.scrollBy({ top: off(), behavior: "instant" });
  window.scrollBy({ top: off(), behavior: "instant" });
}

/** In the next frame the new sheet has its rows. The note comes last, so it wins. */
export function releasePage() {
  requestAnimationFrame(() => {
    for (const mark of marks) {
      const distance = (element: HTMLElement) =>
        Math.abs(element.getBoundingClientRect().top - mark.top);
      const found = all(mark.selector)
        .filter((element) => words(element) === mark.words)
        .sort((a, b) => distance(a) - distance(b))[0];
      if (found)
        scrollBack(
          found,
          mark.top - (mark.lower ? found.getBoundingClientRect().height : 0),
        );
    }
    forgetPage();
  });
}

/** Nothing is held any more: also when the person leaves before the new sheet is drawn. */
export function forgetPage() {
  marks = [];
  document.body.style.minHeight = "";
  document.documentElement.style.overflowAnchor = "";
}

const acted = () => {
  focusEdit = false;
};

/** After Save and Discard the next Edit button takes the focus, unless the person has put it
 * elsewhere or done something else by then. A new record's first read draws Edit anew: that one
 * takes it again. */
export function focusNextEdit() {
  focusEdit = true;
  // a press, or the focus going somewhere else: the same listener is only added once
  for (const type of ["pointerdown", "focusin"])
    window.addEventListener(type, acted, true);
}
export function takeFocus(button: HTMLButtonElement | null) {
  if (!button || !focusEdit) return;
  const free = document.activeElement === document.body;
  if (free) button.focus({ preventScroll: true });
  focusEdit = free; // after our own focus, which the listener saw too
}

import { afterEach, expect, it, vi } from "vitest";
import { forgetPage, holdPage, releasePage } from "./redraw";

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

it.each(["<textarea></textarea>", "<label>Name *</label>"])(
  "scrolls %s back to where it stood when the sheet is drawn anew",
  async (html) => {
    const scrolled = vi.fn();
    window.scrollBy = scrolled;
    const draw = (top: number) => {
      document.body.innerHTML = `<main>${html}</main>`;
      document.querySelector("main")!.firstElementChild!.getBoundingClientRect =
        () => ({ top, bottom: top + 80, width: 10 }) as DOMRect;
    };
    draw(100);
    holdPage();
    draw(300);
    releasePage();
    await new Promise((done) => requestAnimationFrame(done));
    expect(scrolled).toHaveBeenCalledWith({ top: 200, behavior: "instant" });
    expect(document.body.style.minHeight).toBe("");
  },
);

it("holds nothing on the next page when the person left before the new sheet", async () => {
  const scrolled = vi.fn();
  window.scrollBy = scrolled;
  document.body.innerHTML = "<main><label>Name</label></main>";
  document.querySelector("label")!.getBoundingClientRect = () =>
    ({ top: 100, bottom: 120, width: 10 }) as DOMRect;
  holdPage();
  expect(document.body.style.minHeight).not.toBe("");
  forgetPage();
  releasePage();
  await new Promise((done) => requestAnimationFrame(done));
  expect(document.body.style.minHeight).toBe("");
  expect(scrolled).not.toHaveBeenCalled();
});

import { useRef } from "react";
import { render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useKeptPlace } from "./thread";

afterEach(() => vi.restoreAllMocks());

function Box({ top }: { top: number }) {
  const box = useRef<HTMLTextAreaElement>(null);
  useKeptPlace("note", box);
  return (
    <textarea
      ref={(area) => {
        box.current = area;
        if (area)
          area.getBoundingClientRect = () =>
            ({ top, bottom: top + 80 }) as DOMRect;
      }}
    />
  );
}

/** The note in sight, not being written, is drawn anew 200px lower while `field` has the focus. */
async function redrawn(field: "another field" | "none") {
  const scrolled = vi.fn();
  window.scrollBy = scrolled;
  const page = (at: number) => (
    <>
      <input />
      <Box key={at} top={at} />
    </>
  );
  const shown = render(page(100));
  shown.rerender(page(300));
  if (field === "another field")
    shown.container.querySelector("input")!.focus();
  await new Promise((done) => requestAnimationFrame(done));
  shown.unmount();
  return scrolled;
}

it("keeps the note in sight where it was", async () => {
  const scrolled = await redrawn("none");
  expect(scrolled).toHaveBeenCalledWith({ top: 200, behavior: "instant" });
});

it("leaves the page with the field the person went to", async () => {
  expect(await redrawn("another field")).not.toHaveBeenCalled();
});

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { App } from "../App";
import { makeRouter } from "../router";
import { warmViews } from "../test-data";
import { appsData } from "../test-apps";

// jsdom has no layout: every entry is 100 wide, and the menu row is as wide as the test says.
let room = 0;
const resize: ((entries: []) => void)[] = [];
const items = Array.from({ length: 12 }, (_, i) => ({
  key: `e${i}`,
  label: `Entry ${i}`,
  route: `/e${i}`,
  ...(i >= 9 ? { section: { key: "late", label: "Late" } } : {}),
  action: {
    type: "client" as const,
    tag: `e${i}`,
    parameters: {},
  },
}));

beforeAll(warmViews, 60_000);
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("moves the last entries into More, with their headings, and brings them back", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ count: 0, results: [] }))),
  );
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private run: (entries: []) => void) {}
      observe() {
        resize.push(this.run);
      }
      unobserve() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(100);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
    () => room,
  );
  room = 500;
  const user = userEvent.setup();
  render(
    <App
      startData={appsData([{ key: "big", label: "Big", items }])}
      router={makeRouter(createMemoryHistory({ initialEntries: ["/e0"] }))}
    />,
  );
  const menu = await screen.findByRole("navigation", { name: "Main menu" });
  const names = () =>
    [...menu.querySelectorAll("a, button")].map((e) => e.textContent);
  // four entries of 100 and More fit in 500
  expect(names()).toEqual(["Entry 0", "Entry 1", "Entry 2", "Entry 3", "More"]);
  await user.click(within(menu).getByRole("button", { name: "More" }));
  await screen.findByRole("menu", { name: "More" });
  expect(screen.getAllByRole("menuitem").map((e) => e.textContent)).toEqual(
    items.slice(4).map((i) => i.label),
  );
  expect(screen.getByRole("group", { name: "Late" })).toBeTruthy();
  await user.keyboard("{Escape}");
  room = 2000;
  const { act } = await import("@testing-library/react");
  act(() => resize.forEach((run) => run([])));
  expect(names()).toEqual([...items.slice(0, 9).map((i) => i.label), "Late"]);
});

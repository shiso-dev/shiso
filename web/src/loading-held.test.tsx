// Decision 0175: while the next page loads, the held screen does not move and a pointer that only
// passes over a row (a prefetch) does not make the page busy.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import type { ViewMetadata } from "./lib/view-types";

const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "held",
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Environments",
    children: [
      { type: "field", key: "name", field: "name", label: "Environment" },
    ],
  },
  form: {
    type: "form",
    key: "form",
    label: "Environment",
    title: "name",
    children: [],
  },
} as unknown as ViewMetadata;
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  actions: {},
}));
let gate: Promise<void> | null = null;
const isRecord = (path: string) => /tenancy\.environment\/\d+$/.test(path);

beforeAll(warmViews, 60_000);
beforeEach(() => {
  gate = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (gate && isRecord(url.pathname)) await gate;
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      const value = url.pathname.includes("/views/")
        ? metadata
        : isRecord(url.pathname)
          ? rows[Number(url.pathname.split("/").at(-1)) - 1]
          : { count: 2, next: null, previous: null, results: rows };
      return new Response(JSON.stringify(value), { status: 200 });
    }),
  );
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
const realSetTimeout = globalThis.setTimeout;
const tick = async (ms: number) => {
  await act(() => vi.advanceTimersByTimeAsync(ms));
  await act(() => new Promise<void>((done) => realSetTimeout(done, 15)));
};
async function listShown() {
  for (let i = 0; i < 200 && !screen.queryByText("Environment 2"); i++)
    await tick(50);
}
const crumbs = () =>
  screen
    .queryAllByRole("navigation", { name: "Breadcrumb" })
    .map((nav) => nav.textContent)
    .join("|");

it("keeps the breadcrumb of the held list until the record replaces it", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={startData} router={router} />);
  await listShown();
  const before = crumbs();
  let open!: () => void;
  gate = new Promise<void>((resolve) => (open = resolve));
  void router.navigate({ to: "/environments/$id", params: { id: "1" } });
  await tick(300);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(crumbs()).toBe(before);
  open();
  for (
    let i = 0;
    i < 200 && screen.queryByRole("heading", { name: "Environments" });
    i++
  )
    await tick(50);
  expect(crumbs()).not.toBe(before);
});

it("a pointer over a row (prefetch) shows no badge and no busy mark", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={startData} router={router} />);
  await listShown();
  gate = new Promise<void>(() => {});
  fireEvent.pointerEnter(screen.getByRole("link", { name: "Environment 1" }));
  await tick(1_000);
  expect(document.querySelector('[aria-busy="true"]')).toBeNull();
  expect(
    screen
      .queryAllByRole("status")
      .find((e) => /Loading/.test(e.textContent ?? "")),
  ).toBeUndefined();
});

// Decision 0175: loading the Odoo way. No skeletons, the old screen stays until the new data
// arrives, one small "Loading…" badge after a delay, Retry after ten seconds.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import type { ViewMetadata } from "./lib/view-types";

const metadata: ViewMetadata = {
  create: { allowed: false, reason: "No." },
  hash: "loading",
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
    children: [
      {
        type: "group",
        key: "details",
        label: "Environment",
        children: [
          { type: "field", key: "name", field: "name", label: "Name" },
        ],
      },
    ],
  },
};
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  actions: {},
}));

type Gate = { promise: Promise<void>; open: () => void };
const newGate = (): Gate => {
  let open!: () => void;
  const promise = new Promise<void>((resolve) => (open = resolve));
  return { promise, open };
};
// A gate holds back every API answer that matches its test: record reads, or all model calls.
let hold: { match: (path: string) => boolean; gate: Gate } | null = null;
const isRecord = (path: string) => /tenancy\.environment\/\d+$/.test(path);

beforeAll(warmViews, 60_000);
beforeEach(() => {
  hold = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (hold?.match(url.pathname)) await hold.gate.promise;
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      const value = url.pathname.includes("/views/")
        ? metadata
        : isRecord(url.pathname)
          ? rows.find(
              (row) => row.id === Number(url.pathname.split("/").at(-1)),
            )
          : { count: 2, next: null, previous: null, results: rows };
      return new Response(JSON.stringify(value), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const realSetTimeout = globalThis.setTimeout;
// Fake time moves by `ms`; a short real pause lets lazy chunks and the mocked fetch settle.
const tick = async (ms: number) => {
  await act(() => vi.advanceTimersByTimeAsync(ms));
  await act(() => new Promise<void>((done) => realSetTimeout(done, 15)));
};
const badge = () =>
  screen
    .queryAllByRole("status")
    .find((e) => /Loading…/.test(e.textContent ?? "")) ?? null;
const busy = () => document.querySelector('[aria-busy="true"]');
const mount = (path: string) => {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  render(<App startData={startData} router={router} />);
  return router;
};
async function listIsShown() {
  await tick(50);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 2"); i++)
    await tick(50);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
}

const goToRecord = (router: ReturnType<typeof mount>) =>
  void router.navigate({ to: "/environments/$id", params: { id: "1" } });
async function until(done: () => boolean) {
  for (let i = 0; i < 200 && !done(); i++) await tick(50);
}
const listGone = () => !screen.queryByRole("heading", { name: "Environments" });

it("keeps the list on screen while a record loads, shows the badge only after 250 ms, offers Try again at 10 s, then swaps in one step", async () => {
  const router = mount("/environments");
  await listIsShown();
  const gate = newGate();
  hold = { match: isRecord, gate };
  goToRecord(router);
  await tick(100);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(screen.getByText("Environment 2")).toBeTruthy();
  expect(badge()).toBeNull();
  expect(busy()).not.toBeNull();
  await tick(200); // 300 ms: past the delay
  expect(badge()).not.toBeNull();
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(screen.getByText("Environment 2")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  await tick(9_800);
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  expect(badge()).not.toBeNull();
  gate.open();
  await until(listGone);
  expect(screen.getByRole("heading", { name: "Environment 1" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Environments" })).toBeNull();
  expect(badge()).toBeNull();
  expect(busy()).toBeNull();
});

it("shows no badge at all for a load that finishes within the delay", async () => {
  const router = mount("/environments");
  await listIsShown();
  const seen: string[] = [];
  const watch = new MutationObserver(() => {
    if (badge()) seen.push("badge");
  });
  watch.observe(document.body, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  const gate = newGate();
  hold = { match: isRecord, gate };
  goToRecord(router);
  await tick(150);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(screen.getByText("Environment 2")).toBeTruthy();
  gate.open();
  await until(listGone);
  await tick(500);
  watch.disconnect();
  expect(screen.getByRole("heading", { name: "Environment 1" })).toBeTruthy();
  expect(seen).toEqual([]);
  expect(busy()).toBeNull();
});

it("on a first load shows the app frame at once, an empty content area, and the badge after the delay", async () => {
  const gate = newGate();
  hold = { match: (path) => path.includes("tenancy.environment"), gate };
  mount("/environments");
  // Real time only: the fake clock stays at 0 while the frame's lazy code loads.
  for (
    let i = 0;
    i < 200 && !screen.queryByRole("link", { name: "Clients" });
    i++
  )
    await act(() => new Promise<void>((done) => realSetTimeout(done, 25)));
  await tick(100);
  expect(screen.getByRole("link", { name: "Clients" })).toBeTruthy();
  const main = screen.getByRole("main");
  expect(main.querySelector("table, [role=grid]")).toBeNull();
  expect(main.textContent).not.toContain("Environment 1");
  expect(badge()).toBeNull();
  expect(busy()).not.toBeNull();
  await tick(200);
  expect(badge()).not.toBeNull();
  expect(document.querySelector("[data-skeleton]")).toBeNull();
  gate.open();
  await listIsShown();
  await tick(10);
  expect(badge()).toBeNull();
  expect(busy()).toBeNull();
});

// Static rules: read the source, since a skeleton is a thing that exists or does not.
const SRC = __dirname;
const sources = (dir = SRC): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory()
      ? sources(join(dir, e.name))
      : /\.(tsx?|css)$/.test(e.name) && !/\.test\./.test(e.name)
        ? [join(dir, e.name)]
        : [],
  );
const read = (file: string) => readFileSync(file, "utf8");

it("has no skeleton anywhere: no Skeleton component, export, class or data attribute", () => {
  const found = sources().filter(
    (file) => /skeleton/i.test(file) || /skeleton/i.test(read(file)),
  );
  expect(found).toEqual([]);
});

it("has one loading indicator component, in the shell, and no screen draws its own loader", () => {
  const indicator = join(SRC, "components", "LoadingIndicator.tsx");
  expect(read(indicator)).toMatch(/export (function|const) LoadingIndicator/);
  expect(read(join(SRC, "components", "Shell.tsx"))).toContain(
    "LoadingIndicator",
  );
  const own =
    /(Loading|Looking for|Opening)[^<>"`{}]*…|Loading \$\{|role="status">\s*Loading/;
  const strays = sources()
    .filter((file) => !file.endsWith("LoadingIndicator.tsx"))
    .filter((file) => !file.includes(join("features", "design")))
    .filter((file) => own.test(read(file)));
  expect(strays).toEqual([]);
});

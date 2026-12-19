// Decision 0175 point 2 on a client page: going to Attention, Security and the like keeps the
// screen being left until the permission check has answered, and the check is still made.
import { useQuery } from "@tanstack/react-query";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "./App";
import { readJSON } from "./api/client";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import { clientActions } from "./components/actions/registry";

const heldRows = {
  queryKey: ["held-rows"],
  queryFn: () => readJSON<{ text: string }>("/api/v1/held-rows"),
};
function Held() {
  const rows = useQuery(heldRows);
  return (
    <>
      <h1>Held action</h1>
      <p>{rows.data?.text}</p>
    </>
  );
}
clientActions.add("test_held", async () => ({
  default: Held,
  queries: (_, queryClient) => [queryClient.prefetchQuery(heldRows)],
}));
const withClientPage = {
  ...startData,
  navigation: {
    ...startData.navigation,
    apps: [
      ...startData.navigation.apps,
      {
        key: "held",
        label: "Held",
        items: [
          {
            key: "held",
            label: "Held",
            route: "/actions/held",
            action: {
              type: "client" as const,
              tag: "test_held",
              parameters: {},
            },
          },
        ],
      },
    ],
  },
};
const metadata = {
  create: { allowed: false, reason: "No." },
  hash: "loading",
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Environments",
    children: [{ type: "field", key: "name", field: "name", label: "Name" }],
  },
  form: { type: "form", key: "form", label: "Environment", children: [] },
};
let release: () => void;
let gate: Promise<void>;
let checks = 0;
let allowed = true;
let holdRows: Promise<void> | undefined;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  checks = 0;
  allowed = true;
  holdRows = undefined;
  gate = new Promise<void>((resolve) => (release = resolve));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.pathname.includes("client-actions")) {
        checks += 1;
        await gate;
        if (!allowed) return new Response("{}", { status: 403 });
        return new Response(
          JSON.stringify({ type: "client", tag: "test_held", parameters: {} }),
        );
      }
      if (url.pathname.includes("held-rows")) {
        await holdRows;
        return new Response(JSON.stringify({ text: "Held rows are in" }));
      }
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata
            : {
                count: 1,
                next: null,
                previous: null,
                results: [{ id: 1, name: "Environment 1", actions: {} }],
              },
        ),
      );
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

it("keeps the previous screen and shows the badge while the permission check is out, then swaps", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={withClientPage} router={router} />);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 1"); i++)
    await tick(50);
  void router.navigate({ to: "/actions/held" });
  await tick(400);
  expect(checks).toBe(1);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Held action" })).toBeNull();
  expect(
    screen
      .queryAllByRole("status")
      .some((e) => /Loading…/.test(e.textContent ?? "")),
  ).toBe(true);
  release();
  for (
    let i = 0;
    i < 200 && !screen.queryByRole("heading", { name: "Held action" });
    i++
  )
    await tick(50);
  expect(screen.getByRole("heading", { name: "Held action" })).toBeTruthy();
  // The page's own data came with it: nothing draws empty first (0175 point 2).
  expect(screen.getByText("Held rows are in")).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Environments" })).toBeNull();
  expect(checks).toBe(1);
});

it("reads the permission check again on every arrival, and refuses the page once it is revoked", async () => {
  release();
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={withClientPage} router={router} />);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 1"); i++)
    await tick(50);
  await router.navigate({ to: "/actions/held" });
  for (
    let i = 0;
    i < 200 && !screen.queryByRole("heading", { name: "Held action" });
    i++
  )
    await tick(50);
  expect(checks).toBe(1);
  await router.navigate({ to: "/environments" });
  await tick(400);
  allowed = false;
  await router.navigate({ to: "/actions/held" });
  await tick(400);
  expect(checks).toBe(2);
  expect(screen.queryByRole("heading", { name: "Held action" })).toBeNull();
});

it("keeps the previous screen until the page's own reads are in, not only the permission check", async () => {
  release();
  let releaseRows!: () => void;
  holdRows = new Promise<void>((resolve) => (releaseRows = resolve));
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/environments"] }),
  );
  render(<App startData={withClientPage} router={router} />);
  for (let i = 0; i < 200 && !screen.queryByText("Environment 1"); i++)
    await tick(50);
  void router.navigate({ to: "/actions/held" });
  await tick(400);
  expect(screen.getByRole("heading", { name: "Environments" })).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Held action" })).toBeNull();
  releaseRows();
  for (
    let i = 0;
    i < 200 && !screen.queryByRole("heading", { name: "Held action" });
    i++
  )
    await tick(50);
  expect(screen.getByText("Held rows are in")).toBeTruthy();
});

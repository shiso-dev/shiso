import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { focusManager, QueryObserver } from "@tanstack/react-query";
import { createServices, pollInterval } from "./services";
import { groupsQuery, listQuery, relatedQuery } from "./view-data";
import { startData } from "../test-data";
import type { ViewNode } from "./view-types";

const read = vi.fn();
vi.mock("../api/client", async (original) => ({
  ...(await original<typeof import("../api/client")>()),
  readJSON: (...args: unknown[]) => read(...args),
}));

const OPERATIONS = "/api/v1/models/operations.operation/";
const page = (...states: string[]) => ({
  count: states.length,
  next: null,
  previous: null,
  results: states.map((state, i) => ({ id: i + 1, state })),
});

beforeEach(() => {
  vi.useFakeTimers();
  read.mockReset();
});
afterEach(() => {
  focusManager.setFocused(undefined);
  vi.useRealTimers();
});

function watch(options: object) {
  const { queryClient } = createServices(startData);
  return new QueryObserver(queryClient, options as never).subscribe(() => {});
}
const later = (ms = 10_000) => vi.advanceTimersByTimeAsync(ms);

it("asks again while an operation waits to start", () => {
  for (const state of ["requested", "planning", "queued"])
    expect(pollInterval("operation", state, true)).toBe(10_000);
  for (const state of [
    "succeeded",
    "failed",
    "canceled",
    "rejected",
    "needs_attention",
    "",
  ])
    expect(pollInterval("operation", state, true)).toBe(false);
  expect(pollInterval("health", undefined, true)).toBe(60_000);
});

it("asks a list of operations again while one can change, in the background", async () => {
  read.mockResolvedValue(page("succeeded", "queued"));
  const stop = watch(listQuery(OPERATIONS, "?ordering=-created_at"));
  await later(0);
  await later();
  expect(read).toHaveBeenCalledTimes(2);
  expect(read.mock.calls[1][1]).toBe(true);
  read.mockResolvedValue(page("succeeded", "failed"));
  await later();
  expect(read).toHaveBeenCalledTimes(3);
  await later(60_000);
  expect(read).toHaveBeenCalledTimes(3);
  stop();
});

it("asks nothing while the tab is at the back, and goes on at the front", async () => {
  read.mockResolvedValue(page("running"));
  focusManager.setFocused(false);
  const stop = watch(listQuery(OPERATIONS));
  await later(0);
  await later(30_000);
  expect(read).toHaveBeenCalledTimes(1);
  focusManager.setFocused(true);
  await later();
  expect(read.mock.calls.length).toBeGreaterThan(1);
  stop();
});

it("leaves the lists of other models alone", async () => {
  read.mockResolvedValue(page("running"));
  const stop = watch(listQuery("/api/v1/models/agents.host/"));
  await later(0);
  await later(60_000);
  expect(read).toHaveBeenCalledTimes(1);
  stop();
});

it("asks the operations tab of a record again, and not as the person", async () => {
  read.mockResolvedValue(page("running"));
  const node = {
    related: { endpoint: OPERATIONS },
    target_filter: "environment",
  } as unknown as ViewNode;
  const stop = watch(relatedQuery(node, 3));
  await later(0);
  await later();
  expect(read).toHaveBeenCalledTimes(2);
  expect(read.mock.calls[0][1]).toBe(false);
  expect(read.mock.calls[1][1]).toBe(true);
  stop();
});

const groups = { groups: [], count: 0, has_more: false };
const probe = (path: unknown) => String(path).includes("page_size=1");

it("reads the group heads again while an operation of the list is under way", async () => {
  let under = 2;
  read.mockImplementation(async (path: string) =>
    probe(path) ? page(...Array<string>(under).fill("queued")) : groups,
  );
  const stop = watch(groupsQuery(OPERATIONS, "?group_by=action_type"));
  const heads = () => read.mock.calls.filter(([path]) => !probe(path));
  await later(0);
  await later();
  expect(heads()).toHaveLength(2);
  expect(heads()[1][1]).toBe(true); // not as the person
  under = 0;
  await later();
  expect(heads()).toHaveLength(3);
  await later(60_000);
  expect(heads()).toHaveLength(3);
  stop();
});

it("reads the rows of the groups again with their heads", async () => {
  read.mockImplementation(async (path: string) =>
    probe(path) ? page("running") : path.includes("group_by") ? groups : page(),
  );
  const { queryClient } = createServices(startData);
  const see = (options: object) =>
    new QueryObserver(queryClient, options as never).subscribe(() => {});
  const rows = () =>
    read.mock.calls.filter(([path]) =>
      String(path).includes("state=succeeded"),
    );
  const stops = [
    see(groupsQuery(OPERATIONS, "?group_by=state")),
    see({
      ...listQuery(OPERATIONS, "?state=succeeded"),
      refetchInterval: false,
    }),
  ];
  await later(0);
  expect(rows()).toHaveLength(1);
  await later();
  await later(0);
  expect(rows()).toHaveLength(2);
  stops.forEach((stop) => stop());
});

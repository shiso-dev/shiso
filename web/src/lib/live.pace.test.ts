import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { QueryObserver } from "@tanstack/react-query";
import { createServices } from "./services";
import { groupsQuery, listQuery } from "./view-data";
import { startData } from "../test-data";

const read = vi.fn();
vi.mock("../api/client", async (original) => ({
  ...(await original<typeof import("../api/client")>()),
  readJSON: (...args: unknown[]) => read(...args),
}));

const OPERATIONS = "/api/v1/models/operations.operation/";
const rows = {
  count: 1,
  next: null,
  previous: null,
  results: [{ id: 1, state: "running" }],
};
const groups = { groups: [], count: 0, has_more: false };
const probe = (path: unknown) => String(path).includes("page_size=1");
const of = (word: string) =>
  read.mock.calls.filter(([path]) => String(path).includes(word));
const heads = () => of("group_by").filter(([path]) => !probe(path));
const later = (ms: number) => vi.advanceTimersByTimeAsync(ms);
let answer: (path: string) => Promise<unknown>;

beforeEach(() => {
  vi.useFakeTimers();
  answer = async (path) =>
    probe(path) || !path.includes("group_by") ? rows : groups;
  read.mockReset();
  read.mockImplementation((path: string) => answer(path));
});
afterEach(() => vi.useRealTimers());

function open(count: number) {
  const { queryClient } = createServices(startData);
  const see = (options: object) =>
    new QueryObserver(queryClient, options as never).subscribe(() => {});
  const stops = Array.from({ length: count }, (_, at) =>
    see({
      ...listQuery(OPERATIONS, `?action_type=${at}`),
      refetchInterval: false,
    }),
  );
  stops.push(see(groupsQuery(OPERATIONS, "?group_by=action_type")));
  return stops;
}

it("reads an opened group once at a time, however slow the answer", async () => {
  const stops = open(1);
  await later(0);
  answer = async (path) =>
    path.includes("action_type=0") && !path.includes("group_by")
      ? new Promise(() => {})
      : probe(path)
        ? rows
        : groups;
  await later(40_000);
  expect(of("action_type=0")).toHaveLength(2); // as opened, and one still on its way
  stops.forEach((stop) => stop());
});

it.each([
  [5, 7],
  [6, 3],
])("asks for %i opened groups at its pace", async (count, reads) => {
  const stops = open(count);
  await later(0);
  await later(60_000);
  expect(heads().length).toBe(reads);
  stops.forEach((stop) => stop());
});

it("goes back to the faster pace once groups are closed", async () => {
  const stops = open(6);
  await later(0);
  await later(30_000); // the second read knows of the six
  stops[0]();
  await later(30_000);
  const before = heads().length;
  await later(20_000);
  expect(heads().length).toBe(before + 2);
  stops.slice(1).forEach((stop) => stop());
});

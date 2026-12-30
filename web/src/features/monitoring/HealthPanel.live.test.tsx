import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { recordQuery } from "../../lib/view-data";
import { arrivalReads } from "../../lib/view-data";
import { panel } from "./arrival";
import HealthPanel from "./HealthPanel";

const read = vi.fn();
vi.mock("../../api/client", async (original) => ({
  ...(await original<typeof import("../../api/client")>()),
  readJSON: (...args: unknown[]) => read(...args),
}));

const HOSTS = "/api/v1/models/agents.host/";
const points = [{ at: "2026-12-17T10:00:00Z", value: 30 }];
const host = () => ({
  id: 1,
  health: {
    status: "healthy",
    look: { label: "Online", tone: "success", icon: "check" },
    agent: {
      connected: true,
      last_seen: new Date(Date.now() - 12_000).toISOString(),
    },
    charts: [
      { subject: "host:1", metric: "host.cpu_permille", label: "CPU load" },
    ],
  },
});
const asked = (part: string) =>
  read.mock.calls.filter(([path]) => String(path).includes(part));

function Page() {
  const record = useQuery(recordQuery(HOSTS, 1)).data;
  return record ? (
    <HealthPanel value={record.health} node={{} as never} record={record} />
  ) : null;
}

beforeEach(() => {
  vi.useFakeTimers();
  read.mockImplementation(async (path: string) =>
    path.includes("series") ? { points } : host(),
  );
});
afterEach(() => vi.useRealTimers());

const later = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

it("counts the heartbeat on without asking", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Page />
    </QueryClientProvider>,
  );
  await later(0);
  const before = read.mock.calls.length;
  expect(screen.getByText(/last heartbeat 12 seconds ago/)).toBeTruthy();
  await later(5_000);
  expect(screen.getByText(/last heartbeat 17 seconds ago/)).toBeTruthy();
  expect(read.mock.calls.length).toBe(before);
});

it("reads health and charts again each minute, and keeps the charts drawn", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Page />
    </QueryClientProvider>,
  );
  await later(0);
  expect(asked("series")).toHaveLength(1);
  const records = read.mock.calls.length - asked("series").length;
  // the second reading never answers: the chart of the first stays
  read.mockImplementation(async (path: string) =>
    path.includes("series") ? new Promise(() => {}) : host(),
  );
  await later(60_000);
  expect(asked("series")).toHaveLength(2);
  expect(asked("series")[1][1]).toBe(true);
  expect(read.mock.calls.length - asked("series").length).toBe(records + 1);
  expect(screen.getByRole("img", { name: /CPU load/ })).toBeTruthy();
});

it("keeps the old chart until the new range is there, and says so if it fails", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Page />
    </QueryClientProvider>,
  );
  await later(0);
  let fail = (() => {}) as (reason: Error) => void;
  read.mockImplementation(() => new Promise((_, reject) => (fail = reject)));
  fireEvent.click(screen.getByRole("button", { name: "7d" }));
  await later(0);
  expect(screen.getByRole("img", { name: /CPU load/ })).toBeTruthy();
  await act(async () => fail(new Error("no")));
  await later(0);
  expect(screen.queryByRole("img", { name: /CPU load/ })).toBeNull();
  expect(screen.getByRole("alert").textContent).toContain("CPU load");
});

it("names a chart while its readings are on their way", async () => {
  read.mockImplementation((path: string) =>
    path.includes("series") ? new Promise(() => {}) : Promise.resolve(host()),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Page />
    </QueryClientProvider>,
  );
  await later(0);
  expect(screen.getByText("CPU load")).toBeTruthy();
});

it("waits at most a second for the charts of an arriving page", async () => {
  read.mockImplementation(() => new Promise(() => {}));
  await panel();
  let arrived = false;
  void arrivalReads.get("health_panel")!(
    host() as never,
    new QueryClient(),
  ).then(() => (arrived = true));
  await later(900);
  expect(arrived).toBe(false);
  await later(200);
  expect(arrived).toBe(true);
});

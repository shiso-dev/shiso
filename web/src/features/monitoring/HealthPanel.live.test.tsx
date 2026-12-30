import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, render, screen } from "@testing-library/react";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { recordQuery } from "../../lib/view-data";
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

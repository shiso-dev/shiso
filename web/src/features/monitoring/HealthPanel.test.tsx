import { expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fields } from "../../components/views/Fields";
import type { RecordData } from "../../lib/view-types";
import HealthPanel from "./HealthPanel";

vi.mock("../../api/client", () => ({
  readJSON: vi.fn(async () => ({
    points: [
      { at: "2026-12-17T10:00:00Z", value: 30 },
      { at: "2026-12-17T10:01:00Z", value: null },
    ],
  })),
}));

const GB = 1024 ** 3;
const ago = (seconds: number) =>
  new Date(Date.now() - seconds * 1000).toISOString();
const server = {
  status: "healthy",
  look: { label: "Online", tone: "success", icon: "check" },
  agent: { connected: true, last_seen: ago(12), version: "1.4.2" },
  advice: "",
  layers: [],
  tiles: [
    { key: "cpu", label: "CPU load", percent: 12.4 },
    {
      key: "memory",
      label: "Memory",
      percent: 61.9,
      used: 9.9 * GB,
      total: 16 * GB,
    },
    {
      key: "disk",
      label: "Disk",
      percent: 92,
      used: 184 * GB,
      total: 200 * GB,
      tone: "warning",
      limit: "above 85 %",
    },
    { key: "uptime", label: "Running since", since: ago(41 * 86400) },
  ],
  values: [
    { key: "host.cpu_permille", label: "CPU load", unit: "‰", value: 124 },
    { key: "host.load1_centi", label: "Load", unit: "×0.01", value: 152 },
    { key: "host.swap_used_bytes", label: "Swap", unit: "bytes", value: 0 },
    { key: "host.net_in_bps", label: "Network", unit: "bytes/s", value: 0 },
  ],
  charts: [
    {
      subject: "host:1",
      metric: "host.cpu_permille",
      label: "CPU load",
      unit: "‰",
    },
    {
      subject: "host:1",
      metric: "host.mem_used_bytes",
      label: "Memory, used",
      unit: "bytes",
    },
  ],
};

function show(value: unknown, record: RecordData = { id: 1 }) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <HealthPanel value={value} node={{} as never} record={record} />
    </QueryClientProvider>,
  );
}

it("says how a server is in percent, GB and days, and in no raw unit", async () => {
  const { container } = show(server);
  expect(screen.getByText("Online")).toBeTruthy();
  expect(
    screen.getByText(/Agent 1\.4\.2, last heartbeat 1\d seconds ago/),
  ).toBeTruthy();
  expect(screen.getByText("12%")).toBeTruthy();
  expect(screen.getByText("9.9 of 16 GB")).toBeTruthy();
  expect(screen.getByText("41 days")).toBeTruthy();
  await waitFor(() => expect(screen.getAllByRole("img")).toHaveLength(2));
  expect(container.textContent).not.toMatch(/‰|×0\.01|bytes/);
  expect(container.textContent).not.toMatch(/\d+\/\d+\/\d{4}/); // one form of a date
});

it("says in words, not only in colour, that a value is over the limit of its alert", () => {
  const { container } = show(server);
  expect(screen.getByText("Alert: above 85 %")).toBeTruthy();
  const bars = [...container.querySelectorAll('dl [aria-hidden="true"]')];
  expect(bars.map((bar) => bar.getAttribute("data-tone"))).toEqual([
    null,
    null,
    "warning",
  ]);
});

it("lists under More values only what no tile says", () => {
  show(server);
  expect(screen.getByText("1.52")).toBeTruthy();
  const more = screen.getByText("More values").closest("details")!;
  expect(more.textContent).not.toContain("CPU load");
});

it("shows what to do, and nothing old, for a server that is silent", () => {
  show({
    ...server,
    look: { label: "Offline", tone: "danger", icon: "cross" },
    agent: { connected: false, last_seen: ago(63 * 86400) },
    advice: "Check that the server is running.",
    tiles: [],
    charts: [],
  });
  expect(screen.getByText(/^No heartbeat for 63 days \(/)).toBeTruthy();
  expect(screen.getByText("Check that the server is running.")).toBeTruthy();
  expect(screen.queryByText("More values")).toBeNull();
  expect(screen.queryByRole("group", { name: "Time range" })).toBeNull();
});

it("shows the checks of an environment and a wrong clock", () => {
  show({
    ...server,
    look: { label: "Odoo hung" },
    layers: [
      { key: "process", label: "Process", state: "ok", look: { label: "OK" } },
      {
        key: "endpoint",
        label: "Endpoint",
        state: "failed",
        look: { label: "Failing" },
      },
    ],
    clock_skewed: true,
    clock_skew_seconds: 10800,
  });
  expect(screen.getByText("Failing")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toMatch(/3 h 0 min off/);
});

it("names the server above its values on an environment, after what is the environment's own", () => {
  const environment = {
    ...server,
    layers: [
      { key: "process", label: "Process", state: "ok", look: server.look },
    ],
  };
  const { container, unmount } = show(environment);
  const heading = screen.getByRole("heading", { name: "Its server" });
  const before = (one: Element, other: Element) =>
    one.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING;
  const tiles = container.querySelector("[data-tile]")!;
  expect(before(heading, tiles)).toBeTruthy();
  expect(before(screen.getByText("Over time"), heading)).toBeTruthy();
  unmount();
  show(server);
  expect(screen.queryByRole("heading", { name: /Its server/ })).toBeNull();
});

it("opens the agent's log for who may read it, on a server only", () => {
  if (!fields.get("logs_panel")) fields.add("logs_panel", () => <p>the log</p>);
  const logs = { subject: "host:1", sources: [{ key: "agent" }] };
  const closed = show(server, { id: 1, can_view_logs: false, logs });
  expect(screen.queryByRole("button", { name: "Agent log" })).toBeNull();
  closed.unmount();
  const env = show(server, {
    id: 1,
    can_view_logs: true,
    logs: { ...logs, subject: "environment:1" },
  });
  expect(screen.queryByRole("button", { name: "Agent log" })).toBeNull();
  env.unmount();
  const never = { ...server, agent: { connected: false, last_seen: null } };
  const waiting = show(never, { id: 1, can_view_logs: true, logs });
  expect(screen.queryByRole("button", { name: "Agent log" })).toBeNull();
  waiting.unmount();
  show(server, { id: 1, can_view_logs: true, logs });
  fireEvent.click(screen.getByRole("button", { name: "Agent log" }));
  expect(screen.getByText("the log")).toBeTruthy();
});

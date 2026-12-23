import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fields } from "../../components/views/Fields";
import "./HealthPanel";

vi.mock("../../api/client", () => ({
  readJSON: vi.fn(async () => ({
    points: [
      { at: "2026-12-17T10:00:00Z", value: 30 },
      { at: "2026-12-17T10:01:00Z", value: null },
    ],
  })),
}));

const health = {
  status: "odoo_hung",
  status_label: "Odoo hung: running, but not answering",
  agent: { connected: true, last_seen: "2026-12-17T10:00:00Z" },
  layers: [
    { key: "process", label: "Process", state: "ok", look: { label: "OK" } },
    {
      key: "endpoint",
      label: "Endpoint",
      state: "failed",
      look: { label: "Failing" },
    },
    {
      key: "business",
      label: "Business check",
      state: "off",
      look: { label: "Off" },
    },
  ],
  values: [
    { key: "host.cpu_permille", label: "CPU load", unit: "‰", value: 120 },
  ],
  clock_skewed: true,
  clock_skew_seconds: 10800,
  charts: [
    {
      subject: "environment:1",
      metric: "e1.http_ms",
      label: "Response time",
      unit: "ms",
    },
  ],
};

function show(value: unknown) {
  const Panel = fields.get("health_panel")!;
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Panel value={value} node={{} as never} record={{ id: 1 }} />
    </QueryClientProvider>,
  );
}

it("names the state, the three layers and the clock problem", async () => {
  show(health);
  expect(screen.getByText(/Odoo hung/)).toBeTruthy();
  expect(screen.getByText("Failing")).toBeTruthy();
  expect(screen.getByText("Off")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toMatch(/10800 seconds/);
  expect(screen.getByText(/120 ‰/)).toBeTruthy();
  await waitFor(() => expect(screen.getByRole("img")).toBeTruthy());
});

it("shows only what is known when nothing has arrived", () => {
  show({
    status: "unknown",
    status_label: "Not known yet",
    agent: { connected: false },
    layers: [],
    values: [],
    charts: [],
  });
  expect(screen.getByText("Not known yet")).toBeTruthy();
  expect(screen.getByText("Not connected")).toBeTruthy();
  expect(screen.queryByRole("group", { name: "Time range" })).toBeNull();
});

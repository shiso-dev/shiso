import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Preferences from "./PreferencesSecurity";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const ROWS = [
  {
    id: 7,
    label: "Chrome on Windows",
    created_at: "2026-11-01T10:00:00Z",
    last_used_at: "2026-11-10T10:00:00Z",
    expires_at: "2026-12-01T10:00:00Z",
    current: true,
  },
  {
    id: 8,
    label: "Safari on iPhone",
    created_at: "2026-11-02T10:00:00Z",
    last_used_at: "2026-11-03T10:00:00Z",
    expires_at: "2026-12-02T10:00:00Z",
    current: false,
  },
];

function setup(rows: typeof ROWS, days = 30) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url);
      const body = path.includes("trusted-browsers")
        ? {
            days,
            browsers: rows,
            two_step_on: true,
            two_step_required: false,
          }
        : path.includes("interface-preferences")
          ? { theme: "system", start_page: "attention", start_project: null }
          : { results: [] };
      return new Response(JSON.stringify(body));
    }),
  );
  const services = createServices(startData);
  services.data.write = vi.fn(async () => null) as never;
  const notify = vi.spyOn(services.notifications, "notify");
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Preferences />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { services, notify, user: userEvent.setup() };
}

it("shows when each trusted browser was trusted and last used, and the period", async () => {
  setup(ROWS);
  expect(await screen.findByText("Chrome on Windows")).toBeTruthy();
  expect(screen.getByText("1 Nov 2026")).toBeTruthy();
  expect(screen.getByText("3 Nov 2026")).toBeTruthy();
  expect(screen.getByText(/skip the code for 30 days/)).toBeTruthy();
});

it("says that one browser was forgotten", async () => {
  const { notify, user } = setup(ROWS);
  await user.click(
    await screen.findByRole("button", { name: "Forget Safari on iPhone" }),
  );
  await waitFor(() =>
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Safari on iPhone forgotten"),
    ),
  );
});

it("says that every browser asks for the code after Forget all (owner, 12 November)", async () => {
  const { notify, user } = setup(ROWS);
  await user.click(await screen.findByRole("button", { name: "Forget all" }));
  await waitFor(() =>
    expect(notify).toHaveBeenCalledWith(
      expect.stringContaining("Every browser asks for the code"),
    ),
  );
});

it("says how to get a trusted browser when there are none", async () => {
  setup([]);
  expect(
    await screen.findByText(
      "No trusted browsers. Tick Trust this browser when you enter your code, and it is not asked for there for 30 days.",
    ),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Forget all" })).toBeNull();
});

it("shows the trusted-browser period from the setting, not a fixed 30 days", async () => {
  setup([], 45);
  expect(
    await screen.findByText(/not asked for there for 45 days/),
  ).toBeTruthy();
  expect(screen.queryByText(/30 days/)).toBeNull();
});

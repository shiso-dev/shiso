import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

afterEach(() => vi.unstubAllGlobals());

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

function setup(rows: typeof ROWS) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      String(url).includes("trusted-browsers")
        ? new Response(JSON.stringify({ days: 30, browsers: rows }))
        : new Response(JSON.stringify({ idle_minutes: 30, max_hours: 12 })),
    ),
  );
  const services = createServices(startData);
  services.data.write = vi.fn(async () => null) as never;
  const notify = vi.spyOn(services.notifications, "notify");
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Security />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { services, notify, user: userEvent.setup() };
}

it("lists each trusted browser and marks this one", async () => {
  setup(ROWS);
  expect(await screen.findByText("Chrome on Windows")).toBeTruthy();
  expect(screen.getByText("Safari on iPhone")).toBeTruthy();
  expect(screen.getAllByText("This browser")).toHaveLength(1);
  expect(screen.getByText("1 Nov 2026")).toBeTruthy();
  expect(screen.getByText(/skip the code for 30 days/)).toBeTruthy();
  expect(screen.getByText("3 Nov 2026")).toBeTruthy();
});

it("forgets one browser and not the others", async () => {
  const { services, notify, user } = setup(ROWS);
  await user.click(
    await screen.findByRole("button", { name: "Forget Safari on iPhone" }),
  );
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session/trusted-browsers/8",
      "DELETE",
    ),
  );
  expect(services.data.write).toHaveBeenCalledTimes(1);
  expect(notify).toHaveBeenCalledWith(
    expect.stringContaining("Safari on iPhone forgotten"),
  );
});

it("forgets all trusted browsers and says so (owner, 12 November)", async () => {
  const { services, notify, user } = setup(ROWS);
  await user.click(await screen.findByRole("button", { name: "Forget all" }));
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session/forget-trusted-browsers",
      "POST",
    ),
  );
  expect(notify).toHaveBeenCalledWith(
    expect.stringContaining("Every browser asks for the code"),
  );
});

it("says how to get a trusted browser when there are none", async () => {
  setup([]);
  expect(
    await screen.findByText(
      "No trusted browsers. Tick Trust this browser when you enter your code to skip it on this browser.",
    ),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Forget all" })).toBeNull();
});

it("shows the trusted-browser period from the setting, not a fixed 30 days", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      String(url).includes("trusted-browsers")
        ? new Response(JSON.stringify({ days: 45, browsers: [] }))
        : new Response(JSON.stringify({ idle_minutes: 30, max_hours: 12 })),
    ),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Security />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  expect(await screen.findByText(/skip the code for 45 days/)).toBeTruthy();
  expect(screen.queryByText(/30 days/)).toBeNull();
});

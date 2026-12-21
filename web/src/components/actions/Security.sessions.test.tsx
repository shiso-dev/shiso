import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

afterEach(() => vi.unstubAllGlobals());

const SESSIONS = [
  {
    id: 3,
    label: "Chrome on Windows",
    ip: "203.0.113.5",
    created_at: "2026-12-01T10:00:00Z",
    last_seen_at: "2026-12-16T10:00:00Z",
    current: true,
  },
  {
    id: 4,
    label: "Firefox on Linux",
    ip: "198.51.100.7",
    created_at: "2026-12-02T10:00:00Z",
    last_seen_at: "2026-12-03T10:00:00Z",
    current: false,
  },
];

function setup(sessions: typeof SESSIONS) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url);
      if (path.includes("session/sessions"))
        return new Response(JSON.stringify({ sessions }));
      if (path.includes("trusted-browsers"))
        return new Response(JSON.stringify({ days: 30, browsers: [] }));
      return new Response(JSON.stringify({ idle_minutes: 30, max_hours: 12 }));
    }),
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

it("lists the signed-in sessions beside the trusted browsers and marks this one", async () => {
  setup(SESSIONS);
  const heading = await screen.findByRole("heading", { name: "Sessions" });
  const section = heading.closest("section") as HTMLElement;
  expect(within(section).getByText("Chrome on Windows")).toBeTruthy();
  expect(within(section).getByText("Firefox on Linux")).toBeTruthy();
  expect(within(section).getByText("198.51.100.7")).toBeTruthy();
  expect(within(section).getAllByText("This session")).toHaveLength(1);
  expect(
    screen.getByRole("heading", { name: "Trusted browsers" }),
  ).toBeTruthy();
});

it("signs one session out and says so", async () => {
  const { services, notify, user } = setup(SESSIONS);
  await user.click(
    await screen.findByRole("button", { name: "Sign out Firefox on Linux" }),
  );
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session/sessions/4",
      "DELETE",
    ),
  );
  expect(services.data.write).toHaveBeenCalledTimes(1);
  expect(notify).toHaveBeenCalledWith(
    expect.stringContaining("Firefox on Linux signed out"),
  );
});

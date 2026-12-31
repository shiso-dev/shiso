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

function setup({
  on,
  required,
  admin = false,
}: {
  on: boolean;
  required: boolean;
  admin?: boolean;
}) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url);
      const body = path.includes("trusted-browsers")
        ? {
            days: 30,
            browsers: on ? ROWS : [],
            two_step_on: on,
            two_step_required: required,
          }
        : path.includes("interface-preferences")
          ? { theme: "system", start_page: "attention", start_project: null }
          : path.includes("navigation-entries")
            ? { results: [] }
            : {};
      return new Response(JSON.stringify(body));
    }),
  );
  const services = createServices({
    ...startData,
    authority: { ...startData.authority, is_administrator: admin },
  });
  services.data.write = vi.fn(async () => null) as never;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Preferences />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { services, user: userEvent.setup() };
}

const section = () =>
  screen.findByRole("heading", { name: "Two-step sign-in" });
const link = (name: string) => screen.queryByRole("link", { name });
const path = (name: string) =>
  screen.getByRole("link", { name }).getAttribute("href")?.split("?")[0];

it("shows an administrator with it on: required, recovery codes, no Turn off", async () => {
  setup({ on: true, required: true, admin: true });
  await section();
  expect(await screen.findByText(/\bis on\b/i)).toBeTruthy();
  expect(screen.getByText(/your role requires/i)).toBeTruthy();
  expect(path("Show recovery codes")).toBe("/accounts/2fa/recovery-codes/");
  expect(link("Turn off")).toBeNull();
  expect(link("Set up")).toBeNull();
});

it("shows an administrator with it off: required, with Set up", async () => {
  setup({ on: false, required: true, admin: true });
  await section();
  expect(await screen.findByText(/\bis off\b/i)).toBeTruthy();
  expect(screen.getByText(/your role requires/i)).toBeTruthy();
  expect(path("Set up")).toBe("/accounts/2fa/totp/activate/");
  expect(link("Turn off")).toBeNull();
  expect(link("Show recovery codes")).toBeNull();
});

it("shows a non-administrator with it off: not required, with Set up", async () => {
  setup({ on: false, required: false });
  await section();
  expect(await screen.findByText(/\bis off\b/i)).toBeTruthy();
  expect(screen.queryByText(/your role requires/i)).toBeNull();
  expect(path("Set up")).toBe("/accounts/2fa/totp/activate/");
  expect(link("Turn off")).toBeNull();
  expect(link("Show recovery codes")).toBeNull();
});

it("offers Turn off when it is on and the role does not require it", async () => {
  setup({ on: true, required: false });
  await section();
  await screen.findByText(/\bis on\b/i);
  expect(path("Turn off")).toBe("/accounts/2fa/totp/deactivate/");
});

it("lists the person's trusted browsers and marks this one", async () => {
  setup({ on: true, required: false });
  expect(await screen.findByText("Chrome on Windows")).toBeTruthy();
  expect(screen.getByText("Safari on iPhone")).toBeTruthy();
  expect(screen.getAllByText("This browser")).toHaveLength(1);
});

it("forgets one browser and not the others", async () => {
  const { services, user } = setup({ on: true, required: false });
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
});

it("forgets all trusted browsers", async () => {
  const { services, user } = setup({ on: true, required: false });
  await user.click(await screen.findByRole("button", { name: "Forget all" }));
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session/forget-trusted-browsers",
      "POST",
    ),
  );
});

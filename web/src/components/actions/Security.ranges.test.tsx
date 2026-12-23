import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

afterEach(() => vi.unstubAllGlobals());

// Deliberately not the shipped numbers (5 to 120 minutes, 1 to 24 hours): whatever the store
// sends is what the page shows, so a copy of the range inside the page would be caught here.
const LIMITS = {
  idle_minutes: 30,
  max_hours: 12,
  ranges: {
    idle_minutes: {
      minimum: 15,
      maximum: 90,
      floor: 2,
      ceiling: 1000,
      warning:
        "This value is outside the suggested range. It is a security setting, so check it before you keep it.",
    },
    max_hours: {
      minimum: 3,
      maximum: 18,
      floor: 1,
      ceiling: 500,
      warning:
        "This value is outside the suggested range. It is a security setting, so check it before you keep it.",
    },
  },
};

function setup() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      String(url).includes("trusted-browsers")
        ? new Response(JSON.stringify({ days: 30, browsers: [] }))
        : new Response(JSON.stringify(LIMITS)),
    ),
  );
  const services = createServices(startData);
  services.data.write = vi.fn(
    async (_url: string, _method: string, body: unknown) => ({
      ...LIMITS,
      ...(body as object),
    }),
  ) as never;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Security />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { services, user: userEvent.setup() };
}

const idle = () =>
  screen.findByLabelText("Sign out after inactivity (minutes)");

it("shows the suggested range from the store as a suggestion, not a limit", async () => {
  setup();
  await idle();
  expect(screen.getByText(/Suggested:? 15 to 90/)).toBeTruthy();
  expect(screen.getByText(/Suggested:? 3 to 18/)).toBeTruthy();
  expect(screen.queryByText(/Between \d+ and \d+/)).toBeNull();
  expect(screen.queryByText(/5 (to|and) 120/)).toBeNull();
});

it("does not use the suggested range as the input's min and max", async () => {
  setup();
  const input = await idle();
  for (const attribute of ["min", "max"]) {
    expect(["15", "90", "5", "120"]).not.toContain(
      input.getAttribute(attribute),
    );
  }
});

it("warns while the value is outside the suggested range and still saves it", async () => {
  const { services, user } = setup();
  const input = await idle();
  expect(screen.queryByText(/outside the suggested range/)).toBeNull();
  await user.clear(input);
  await user.type(input, "300");
  expect(await screen.findByText(/outside the suggested range/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session-limits",
      "PATCH",
      expect.objectContaining({ idle_minutes: 300 }),
    ),
  );
});

it("blocks a value beyond the hard ceiling and says the limit", async () => {
  const { services, user } = setup();
  const input = await idle();
  await user.clear(input);
  await user.type(input, "1001");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/at most 1,?000/)).toBeTruthy();
  expect(services.data.write).not.toHaveBeenCalled();
});

it("blocks a value below the hard floor and says the limit", async () => {
  const { services, user } = setup();
  const input = await idle();
  await user.clear(input);
  await user.type(input, "1");
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText(/at least 2/)).toBeTruthy();
  expect(services.data.write).not.toHaveBeenCalled();
});

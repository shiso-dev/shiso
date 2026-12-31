import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

afterEach(() => vi.unstubAllGlobals());

const RANGE = { minimum: 5, maximum: 120, floor: 1, ceiling: 1000 };
const LIMITS = {
  idle_minutes: 30,
  max_hours: 12,
  ranges: {
    idle_minutes: { ...RANGE, warning: "Suggested: 5 to 120. Check." },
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

it("sends only the limit that was changed, so the other one stays as somebody else left it", async () => {
  const { services, user } = setup();
  const input = await screen.findByLabelText(
    "Sign out after inactivity (minutes)",
  );
  await user.clear(input);
  await user.type(input, "45");
  await user.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(services.data.write).toHaveBeenCalledWith(
      "/api/v1/session-limits",
      "PATCH",
      { idle_minutes: 45 },
    ),
  );
});

it("says the suggested range once, also for a value outside it", async () => {
  const { user } = setup();
  const input = await screen.findByLabelText(
    "Sign out after inactivity (minutes)",
  );
  await screen.findByText("Suggested: 5 to 120.");
  await user.clear(input);
  await user.type(input, "300");
  expect(await screen.findAllByText(/Suggested/)).toHaveLength(1);
  expect(screen.getByText("Suggested: 5 to 120. Check.")).toBeTruthy();
});

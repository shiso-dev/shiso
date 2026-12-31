// TS2: Preferences says why two-step is required, and only one reason.
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import TwoStep from "./TwoStep";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("says that everyone is asked, not that the role asks", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            days: 30,
            browsers: [],
            two_step_on: true,
            two_step_required: true,
            two_step_for_everyone: true,
          }),
        ),
    ),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <TwoStep />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  expect(await screen.findByText("SHISO asks everyone for it.")).toBeTruthy();
  expect(screen.getByText("Required")).toBeTruthy();
  expect(screen.queryByText(/your role requires/i)).toBeNull();
  expect(screen.queryByRole("link", { name: "Turn off" })).toBeNull();
});

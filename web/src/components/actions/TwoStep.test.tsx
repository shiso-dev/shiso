import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import PreferencesSecurity from "./PreferencesSecurity";

it("shows until when each browser is trusted, which a shorter setting brings forward", async () => {
  const browser = {
    id: 7,
    label: "Chrome on Windows",
    created_at: "2026-11-01T10:00:00Z",
    last_used_at: "2026-11-10T10:00:00Z",
    expires_at: "2026-11-15T10:00:00Z",
    current: true,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async (url: string) =>
        new Response(
          JSON.stringify(
            String(url).includes("trusted-browsers")
              ? {
                  days: 14,
                  browsers: [browser],
                  two_step_on: true,
                  two_step_required: false,
                }
              : { theme: "system", start_page: "attention", results: [] },
          ),
        ),
    ),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <PreferencesSecurity />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  expect(
    await screen.findByRole("columnheader", { name: "Trusted until" }),
  ).toBeTruthy();
  expect(screen.getByText("15 Nov 2026")).toBeTruthy();
});

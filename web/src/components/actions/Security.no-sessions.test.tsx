import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

it("keeps the sign-out times on Settings, Security and lists no sessions", async () => {
  const asked = vi.fn(async (url: string) =>
    Response.json(
      String(url).includes("session/sessions")
        ? { sessions: [] }
        : { idle_minutes: 30, max_hours: 12 },
    ),
  );
  vi.stubGlobal("fetch", asked);
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Security />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await screen.findByLabelText("Sign out after inactivity (minutes)");
  expect(screen.getByLabelText("Longest sign-in (hours)")).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Sessions" })).toBeNull();
  expect(
    asked.mock.calls.filter(([url]) => String(url).includes("sessions")),
  ).toEqual([]);
});

import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Security from "./Security";

afterEach(() => vi.unstubAllGlobals());

// One warning sentence (0162): the server builds it (Setting.warning) and sends it in `ranges`;
// the page shows that text and keeps no copy of its own.
const SERVER_TEXT = "Server wording: this is far from the suggested numbers.";
const LIMITS = {
  idle_minutes: 30,
  max_hours: 12,
  ranges: {
    idle_minutes: {
      minimum: 15,
      maximum: 90,
      floor: 2,
      ceiling: 1000,
      warning: SERVER_TEXT,
    },
    max_hours: {
      minimum: 3,
      maximum: 18,
      floor: 1,
      ceiling: 500,
      warning: "Other server wording for hours.",
    },
  },
};

const idle = () =>
  screen.findByLabelText("Sign out after inactivity (minutes)");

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
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <Security />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return userEvent.setup();
}

it("shows the server's warning text for a value outside the suggested range", async () => {
  const user = setup();
  const input = await idle();
  expect(screen.queryByText(SERVER_TEXT)).toBeNull();
  await user.clear(input);
  await user.type(input, "300");
  expect(await screen.findByText(SERVER_TEXT)).toBeTruthy();
});

it("keeps no warning sentence of its own", async () => {
  const user = setup();
  const input = await idle();
  await user.clear(input);
  await user.type(input, "300");
  await screen.findByText(SERVER_TEXT);
  expect(screen.queryByText(/It is a security setting/)).toBeNull();
  expect(screen.queryByText(/outside the suggested range/)).toBeNull();
});

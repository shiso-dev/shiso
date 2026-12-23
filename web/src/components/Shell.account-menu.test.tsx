import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../App";
import { startData } from "../test-data";
import { makeRouter } from "../router";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("the account menu has no Two-step sign-in item (it lives in Preferences)", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ count: 0, results: [] }), {
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
  const router = makeRouter(createMemoryHistory({ initialEntries: ["/"] }));
  const user = userEvent.setup();
  render(<App startData={startData} router={router} />);
  await user.click(await screen.findByRole("button", { name: "Account menu" }));
  await screen.findByRole("menu", { name: "Account menu" });
  expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeTruthy();
  expect(
    screen.queryByRole("menuitem", { name: "Two-step sign-in" }),
  ).toBeNull();
});

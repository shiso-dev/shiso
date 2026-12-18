import { render, screen } from "@testing-library/react";
import axe from "axe-core";
import { expect, test, vi } from "vitest";
import { App } from "./App";
import { startData } from "./test-data";
import { makeRouter } from "./router";
import { createMemoryHistory } from "@tanstack/react-router";

test("the shell exposes a main landmark, navigation and an accessible page", async () => {
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (input) => {
      const path = new URL(String(input)).pathname;
      return new Response(
        JSON.stringify(
          path.includes("client-actions")
            ? { type: "client", tag: "attention", parameters: {} }
            : path.includes("interface-preferences")
              ? {
                  start_page: "attention",
                  start_project: null,
                  action_views: {},
                  theme: "system",
                }
              : { count: 0, results: [], next: null, previous: null },
        ),
      );
    });
  const router = makeRouter(createMemoryHistory({ initialEntries: ["/"] }));
  const { container } = render(<App startData={startData} router={router} />);
  expect(await screen.findByRole("main")).toBeTruthy();
  expect(
    await screen.findByRole(
      "heading",
      { name: "Attention", level: 1 },
      { timeout: 5000 },
    ),
  ).toBeTruthy();
  const result = await axe.run(container, {
    // jsdom has no layout; real-browser contrast checks belong to the e2e suite.
    rules: { "color-contrast": { enabled: false } },
  });
  expect(result.violations).toEqual([]);
  fetcher.mockRestore();
});

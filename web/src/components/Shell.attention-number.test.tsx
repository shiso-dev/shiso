import { cleanup, render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../App";
import { startData } from "../test-data";
import { makeRouter } from "../router";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("the header's number is what is urgent and mine, and opens exactly that", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      const count = url.includes("mine=true") ? 3 : 9;
      return new Response(JSON.stringify({ count, results: [] }), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  const router = makeRouter(createMemoryHistory({ initialEntries: ["/"] }));
  render(<App startData={startData} router={router} />);
  const number = await screen.findByRole("link", { name: "Attention, 3" });
  expect(number.getAttribute("href")).toContain("mine=true");
});

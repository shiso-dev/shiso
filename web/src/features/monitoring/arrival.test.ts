import { afterEach, expect, it, vi } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import { ARRIVAL_WAIT_MS } from "../../lib/limits";
import { arrivalReads } from "../../lib/view-data";
import "./arrival";

// the panel's code never arrives
vi.mock("./HealthPanel", () => new Promise(() => {}));
afterEach(() => vi.useRealTimers());

it("opens the page after a second when the panel's code never arrives", async () => {
  vi.useFakeTimers();
  let arrived = false;
  void arrivalReads.get("health_panel")!(
    { health: { charts: [] } } as never,
    new QueryClient(),
  ).then(() => (arrived = true));
  await vi.advanceTimersByTimeAsync(ARRIVAL_WAIT_MS - 1);
  expect(arrived).toBe(false);
  await vi.advanceTimersByTimeAsync(1);
  expect(arrived).toBe(true);
});

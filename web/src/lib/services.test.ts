import { expect, it } from "vitest";
import { createServices, pollInterval } from "./services";
import { startData } from "../test-data";

it("uses the server tree directly without another request", () => {
  const client = createServices(startData);
  expect(client.navigation).toBe(startData.navigation);
  expect(client.queryClient.getDefaultOptions().queries?.refetchInterval).toBe(
    false,
  );
});
it("offers Q6 intervals only for visible pages that need them", () => {
  expect(pollInterval("overview", undefined, true)).toBe(60_000);
  for (const state of ["running", "verifying", "waiting_for_approval"])
    expect(pollInterval("operation", state, true)).toBe(10_000);
  expect(pollInterval("operation", "succeeded", true)).toBe(false);
  expect(pollInterval("other", undefined, true)).toBe(false);
  expect(pollInterval("overview", undefined, false)).toBe(false);
});

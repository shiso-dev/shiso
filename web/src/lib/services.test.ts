import { ApiError } from "../api/client";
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
  for (const state of [
    "running",
    "verifying",
    "canceling",
    "waiting_for_approval",
  ])
    expect(pollInterval("operation", state, true)).toBe(10_000);
  expect(pollInterval("operation", "succeeded", true)).toBe(false);
  expect(pollInterval("other", undefined, true)).toBe(false);
  expect(pollInterval("overview", undefined, false)).toBe(false);
});

it("takes a refusal as the answer and tries only a failed connection or server again", () => {
  const { queryClient } = createServices(startData);
  const retry = queryClient.getDefaultOptions().queries!.retry as (
    count: number,
    error: Error,
  ) => boolean;
  expect(
    [404, 403, 400].map((status) => retry(0, new ApiError(status))),
  ).toEqual([false, false, false]);
  expect(retry(0, new ApiError(503))).toBe(true);
  expect(retry(0, new TypeError("offline"))).toBe(true);
  expect(retry(1, new ApiError(503))).toBe(false);
});

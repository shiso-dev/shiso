import { afterEach, expect, it, vi } from "vitest";
import { loadViews } from "./view-data";
import { readJSON } from "../api/client";
import type { ViewMetadata } from "./view-types";

afterEach(() => vi.unstubAllGlobals());
it("reuses matching metadata hashes in this session and accepts a changed declaration", async () => {
  let hash = "first";
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            hash,
            list: {},
            form: {},
            filters: {},
            actions: [],
          }),
        ),
    ),
  );
  const cache = new Map<string, ViewMetadata>();
  const first = await loadViews("tenancy.Environment", cache);
  expect(await loadViews("tenancy.Environment", cache)).toBe(first);
  hash = "changed";
  expect(await loadViews("tenancy.Environment", cache)).not.toBe(first);
  expect(cache.size).toBe(2);
});
it("refuses foreign pagination links before issuing a request", async () => {
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  await expect(
    readJSON("https://foreign.example/api/v1/models/tenancy.environment/"),
  ).rejects.toThrow("same-origin");
  expect(fetcher).not.toHaveBeenCalled();
});

import { expect, it } from "vitest";
import { createServices } from "./services";
import { columnsQuery, groupsQuery, listQuery, recordQuery } from "./view-data";
import { entriesQuery, preferencesQuery } from "./interface-state";
import { STALE_FRESH_MS } from "./limits";
import { startData } from "../test-data";

// The freshness rule (U5r3a): defaults live in createServices; a query that differs says why.
const defaults =
  createServices(startData).queryClient.getDefaultOptions().queries;

it("the services give every query a stale time and refetch it on focus", () => {
  expect(defaults?.staleTime).toBe(STALE_FRESH_MS);
  expect(defaults?.refetchOnWindowFocus).toBe(true);
});

it("every query factory has a stale time, its own or the default", () => {
  const factories = {
    columns: columnsQuery("m"),
    groups: groupsQuery("/api/v1/m", ""),
    list: listQuery("/api/v1/m"),
    record: recordQuery("/api/v1/m", 1),
    preferences: preferencesQuery,
    entries: entriesQuery,
  };
  for (const [name, options] of Object.entries(factories)) {
    const stale = options.staleTime ?? defaults?.staleTime;
    expect(stale, name).toBeGreaterThan(0);
    expect(options.refetchOnWindowFocus, name).not.toBe(false);
  }
});

const sources = import.meta.glob("/src/**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;
// The pager walks a frozen page of ids: it must not change under the person's hand.
const ALLOWED = ["/src/components/views/RecordPager.tsx"];

it("no query opts out of the freshness rule except the record pager", () => {
  const offenders = Object.entries(sources)
    .filter(([file]) => !file.includes(".test.") && !ALLOWED.includes(file))
    .filter(([, text]) =>
      /refetchOnWindowFocus:\s*false|staleTime:\s*Infinity/.test(text),
    )
    .map(([file]) => file);
  expect(offenders).toEqual([]);
});

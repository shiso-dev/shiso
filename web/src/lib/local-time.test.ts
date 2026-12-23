import { afterEach, beforeEach, expect, it } from "vitest";
import { fromLocalInput, toLocalInput } from "./local-time";
import { savedValues } from "./use-record-form";
import type { ViewNode } from "./view-types";

const zone = process.env.TZ;
beforeEach(() => void (process.env.TZ = "Asia/Karachi"));
afterEach(() => {
  if (zone === undefined) delete process.env.TZ;
  else process.env.TZ = zone;
});

it("shows a stored time in the person's own time zone and sends it back unchanged", () => {
  expect(toLocalInput("2026-12-24T17:00:00Z")).toBe("2026-12-24T22:00");
  expect(fromLocalInput("2026-12-24T22:00")).toBe("2026-12-24T17:00:00.000Z");
});
it("keeps the seconds a time has", () => {
  expect(toLocalInput("2026-12-24T17:00:05Z")).toBe("2026-12-24T22:00:05");
  expect(fromLocalInput(toLocalInput("2026-12-24T17:00:05.250Z"))).toBe(
    "2026-12-24T17:00:05.250Z",
  );
});
it("leaves an empty or unreadable value for the server to judge", () => {
  expect(toLocalInput(undefined)).toBe("");
  expect(fromLocalInput("")).toBe("");
  expect(fromLocalInput("soon")).toBe("soon");
});
it("a record form sends the typed local time as an exact moment", () => {
  const starts: ViewNode = {
    type: "field",
    key: "starts_at",
    field: "starts_at",
    label: "Starts",
    input: { type: "datetime", required: true },
  };
  expect(
    savedValues([starts], { starts_at: "2026-12-24T22:00", reason: "Work" }),
  ).toEqual({ starts_at: "2026-12-24T17:00:00.000Z", reason: "Work" });
});
it("sends a time nobody touched exactly as it was stored", () => {
  const starts: ViewNode = {
    type: "field",
    key: "starts_at",
    field: "starts_at",
    label: "Starts",
    input: { type: "datetime", required: true },
  };
  const stored = { id: 1, starts_at: "2026-12-24T17:00:05.250123Z" };
  expect(
    savedValues(
      [starts],
      { starts_at: toLocalInput(stored.starts_at) },
      stored,
    ),
  ).toEqual({ starts_at: stored.starts_at });
});

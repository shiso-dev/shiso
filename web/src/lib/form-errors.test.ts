import { expect, it } from "vitest";
import { formErrors, lineErrors } from "./form-errors";

it("keeps field, non-field, unknown and nested errors", () => {
  expect(
    formErrors(
      {
        name: ["Required."],
        non_field_errors: ["Conflict."],
        other: { nested: ["Try again."] },
      },
      new Set(["name"]),
    ),
  ).toEqual({
    fields: { name: ["Required."] },
    alert: ["Conflict.", "other.nested: Try again."],
  });
});
it("names rows and columns in plain words while preserving unknown row errors", () => {
  expect(lineErrors({ non_field_errors: ["Too many rows."] }, [])).toEqual([
    "Too many rows.",
  ]);
  expect(lineErrors({ "0": null }, [])).toEqual(["Row 1: null"]);
  expect(
    lineErrors(
      [{}, { quantity: ["Use at least 1."], extra: { nested: "Keep this." } }],
      [{ name: "quantity", label: "Quantity" }],
    ),
  ).toEqual([
    "Row 2, Quantity: Use at least 1.",
    "Row 2, extra.nested: Keep this.",
  ]);
});
it.each(
  ["plain", ["one", { another: ["two"] }], null, 42, {}, [], false].map(
    (value) => [value],
  ),
)("never drops an unrecognised error shape: %j", (error) => {
  const result = formErrors(error, new Set());
  expect(result.alert.length).toBeGreaterThan(0);
  expect(result.alert.join(" ").length).toBeGreaterThan(0);
});

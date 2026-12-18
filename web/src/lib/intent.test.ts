import { expect, it } from "vitest";
import { createIntent } from "./intent";

it("keeps the key for the same request until the intent ends", () => {
  const intent = createIntent();
  const first = intent.keyFor({ name: "A" });
  expect(intent.keyFor({ name: "A" })).toBe(first);
  intent.clear();
  expect(intent.keyFor({ name: "A" })).not.toBe(first);
});

it("gives a changed request a new key (the server would answer the old one with 409)", () => {
  const intent = createIntent();
  const first = intent.keyFor({ name: "A" });
  expect(intent.keyFor({ name: "B" })).not.toBe(first);
});

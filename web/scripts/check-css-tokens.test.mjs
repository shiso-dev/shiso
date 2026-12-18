import assert from "node:assert/strict";
import { test } from "node:test";
import { rawPixels } from "./check-css-tokens.mjs";
test("rejects dimensions, shadows, fractions and non-hairline borders", () => {
  assert.equal(
    rawPixels(
      ".x { border-radius: 1px; border-spacing: 1px; border-inline-end-width: 1px; }",
    ).length,
    2,
  );
  assert.equal(
    rawPixels("@media (width <= 375px) { .x { width: var(--control); } }")
      .length,
    1,
  );
  assert.equal(
    rawPixels(
      ".x { width: 36px; padding: .5px; box-shadow: 0 4px 20px black; border: 2px solid; }",
    ).length,
    5,
  );
  assert.equal(
    rawPixels(
      ".x { width: var(--control); border: 1px solid black; outline: 2px solid; outline-offset: -2px; } /* width: 50px; */",
    ).length,
    0,
  );
});

import { expect, it } from "vitest";
import { swipeOutcome } from "./swipe";

it("dismisses past the distance threshold", () => {
  expect(swipeOutcome(130, 0.05, 300)).toBe("dismiss");
});
it("dismisses a quick flick over a short distance", () => {
  expect(swipeOutcome(40, 0.9, 300)).toBe("dismiss");
});
it("springs back when short and slow, and when the flick is tiny", () => {
  expect(swipeOutcome(60, 0.1, 300)).toBe("back");
  expect(swipeOutcome(10, 2, 300)).toBe("back");
  expect(swipeOutcome(0, 0, 300)).toBe("back");
});

import { expect, it } from "vitest";
import { inSafeTriangle } from "./safe-triangle";

const submenu = { left: 200, right: 300, top: 0, bottom: 100 };
it("keeps a diagonal path toward the submenu inside the triangle", () => {
  const from = { x: 50, y: 10 };
  for (const [x, y] of [
    [100, 20],
    [150, 40],
    [190, 80],
  ])
    expect(inSafeTriangle({ x, y }, from, submenu)).toBe(true);
});
it("lets the pointer go to other items when it moves away from the submenu", () => {
  const from = { x: 50, y: 10 };
  expect(inSafeTriangle({ x: 50, y: 150 }, from, submenu)).toBe(false);
  expect(inSafeTriangle({ x: 20, y: 40 }, from, submenu)).toBe(false);
  expect(inSafeTriangle({ x: 120, y: 190 }, from, submenu)).toBe(false);
});
it("counts the submenu itself, and works for a submenu opening to the left", () => {
  expect(inSafeTriangle({ x: 250, y: 50 }, { x: 0, y: 0 }, submenu)).toBe(true);
  const left = { left: 0, right: 100, top: 0, bottom: 100 };
  expect(inSafeTriangle({ x: 150, y: 40 }, { x: 300, y: 10 }, left)).toBe(true);
  expect(inSafeTriangle({ x: 150, y: 400 }, { x: 300, y: 10 }, left)).toBe(
    false,
  );
});

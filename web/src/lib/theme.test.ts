import { afterEach, expect, it, vi } from "vitest";
import { applyTheme } from "./theme";

afterEach(() => {
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.themeChoice;
  vi.restoreAllMocks();
});

it.each(["light", "dark"] as const)("an explicit %s choice wins", (choice) => {
  applyTheme(choice);
  expect(document.documentElement.dataset.theme).toBe(choice);
  expect(document.documentElement.dataset.themeChoice).toBe(choice);
});

it.each([
  [true, "dark"],
  [false, "light"],
])("system follows the device (dark device: %s)", (dark, shown) => {
  vi.spyOn(window, "matchMedia").mockReturnValue({
    matches: dark,
  } as MediaQueryList);
  applyTheme("system");
  expect(document.documentElement.dataset.theme).toBe(shown);
  expect(document.documentElement.dataset.themeChoice).toBe("system");
});

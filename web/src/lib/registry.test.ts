import { describe, expect, it } from "vitest";
import { registry } from "./registry";

describe("registry", () => {
  it("adds and gets an entry", () => {
    const r = registry<number>();
    r.add("a", 1);
    expect(r.get("a")).toBe(1);
    expect(r.names()).toEqual(["a"]);
  });

  it("refuses a duplicate name", () => {
    const r = registry<number>();
    r.add("a", 1);
    expect(() => r.add("a", 2)).toThrow("Duplicate registry entry: a");
  });

  it("returns the same registry for a category name", () => {
    expect(registry.category("fields")).toBe(registry.category("fields"));
    expect(registry.category("fields")).not.toBe(registry.category("actions"));
  });
});

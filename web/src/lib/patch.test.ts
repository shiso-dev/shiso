import { afterEach, describe, expect, it } from "vitest";
import { patch } from "./patch";

class Greeter {
  name = "world";
  greet() {
    return `hello ${this.name}`;
  }
}

describe("patch", () => {
  const undo: (() => void)[] = [];
  afterEach(() =>
    undo
      .splice(0)
      .reverse()
      .forEach((f) => f()),
  );

  it("changes a method, calls the original through super, and is undone", () => {
    const unpatch = patch(Greeter.prototype, {
      greet() {
        return `${super.greet()}!`;
      },
    });
    expect(new Greeter().greet()).toBe("hello world!");
    unpatch();
    expect(new Greeter().greet()).toBe("hello world");
  });

  it("patches a class through its prototype", () => {
    undo.push(
      patch(Greeter, {
        greet() {
          return `${super.greet()}?`;
        },
      }),
    );
    expect(new Greeter().greet()).toBe("hello world?");
  });

  it("stacks, and undoes in reverse order", () => {
    const first = patch(Greeter, {
      greet() {
        return `${super.greet()}1`;
      },
    });
    const second = patch(Greeter, {
      greet() {
        return `${super.greet()}2`;
      },
    });
    expect(new Greeter().greet()).toBe("hello world12");
    second();
    first();
    expect(new Greeter().greet()).toBe("hello world");
  });
});

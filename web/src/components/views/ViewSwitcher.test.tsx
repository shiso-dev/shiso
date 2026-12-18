import { expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));

async function switcher(views: string[], value: string, change = vi.fn()) {
  const { ViewSwitcher } = await import("./ViewSwitcher");
  render(<ViewSwitcher views={views} value={value} change={change} />);
  return change;
}

it("shows List and Cards buttons, each with an icon, when two collection views are offered", async () => {
  await switcher(["card", "list"], "card");
  for (const name of ["List", "Cards"]) {
    const button = screen.getByRole("button", { name });
    expect(button.querySelector("svg")).not.toBeNull();
  }
  expect(
    screen.getByRole("button", { name: "Cards" }).getAttribute("aria-pressed"),
  ).toBe("true");
  expect(
    screen.getByRole("button", { name: "List" }).getAttribute("aria-pressed"),
  ).toBe("false");
});

it("shows no switch when only one collection view is offered", async () => {
  await switcher(["list"], "list");
  expect(screen.queryAllByRole("button")).toHaveLength(0);
});

it("does not count form or workspace as a collection view", async () => {
  await switcher(["list", "workspace", "form"], "list");
  expect(screen.queryAllByRole("button")).toHaveLength(0);
});

it("asks for the other view when a button is pressed", async () => {
  const change = await switcher(["card", "list"], "card");
  fireEvent.click(screen.getByRole("button", { name: "List" }));
  expect(change).toHaveBeenCalledWith("list");
});

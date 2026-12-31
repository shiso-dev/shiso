import { act, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { notify, Toasts } from "./Toasts";

vi.mock("./views/RecordLink", () => ({
  RecordLink: ({ to, children }: { to: string; children: string }) => (
    <a href={to}>{children}</a>
  ),
}));

it("leads to what the message is about", () => {
  render(<Toasts />);
  act(() =>
    notify("Scan started.", "success", {
      to: "/operations/7",
      label: "Operation",
      words: "Open the operation",
    }),
  );
  expect(
    screen.getByText("Scan started.", { selector: "li span" }),
  ).toBeTruthy();
  expect(
    screen.getByRole("link", { name: "Open the operation" }),
  ).toHaveProperty("pathname", "/operations/7");
});

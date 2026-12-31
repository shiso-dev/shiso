import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { notify, Toasts } from "./Toasts";

vi.mock("./views/RecordLink", () => ({
  RecordLink: ({ to, children }: { to: string; children: string }) => (
    <a href={to}>{children}</a>
  ),
}));

it("goes with F6 to a message's link too", async () => {
  const user = userEvent.setup();
  render(<Toasts />);
  act(() => {
    notify("Scan started.", "success", {
      to: "/operations/7",
      label: "Operation",
      words: "Open the operation",
    });
  });
  await user.keyboard("{F6}");
  expect(document.activeElement).toBe(
    screen.getByRole("link", { name: "Open the operation" }),
  );
});

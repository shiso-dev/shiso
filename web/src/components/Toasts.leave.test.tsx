import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { notify, Toasts } from "./Toasts";

vi.mock("./views/RecordLink", () => ({
  RecordLink: ({ to, children }: { to: string; children: string }) => (
    <a href={to} onClick={(event) => event.preventDefault()}>
      {children}
    </a>
  ),
}));
afterEach(cleanup);

it("goes when its link is used, though the link keeps the focus", () => {
  render(<Toasts />);
  act(() =>
    notify("Scan started.", "success", {
      to: "/operations/7",
      label: "Operation",
      words: "Open the operation",
    }),
  );
  const link = screen.getByRole("link", { name: "Open the operation" });
  act(() => link.focus());
  fireEvent.click(link); // what a mouse does, and Enter on a link
  expect(screen.queryByRole("link", { name: "Open the operation" })).toBeNull();
});

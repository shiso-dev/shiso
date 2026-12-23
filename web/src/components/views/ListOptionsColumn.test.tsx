import { beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { ViewNode } from "../../lib/view-types";
import { ListView } from "./ListView";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));
beforeEach(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

it("gives every row a cell for the options column as soon as the list has one", () => {
  const props = {
    node: {
      type: "list",
      key: "list",
      label: "Projects",
      children: [{ type: "field", key: "name", field: "name", label: "Name" }],
    } as ViewNode,
    rows: [{ id: 1, name: "Acme" }],
    route: "/projects",
    ordering: "",
    sort: () => undefined,
    open: () => undefined,
    prefetch: () => undefined,
  };
  const { rerender } = render(<ListView {...props} />);
  rerender(<ListView {...props} columnControl={<button>Columns</button>} />);
  const cells = (row: HTMLElement) =>
    row.querySelectorAll("th, td, [role=gridcell], [role=rowheader]").length;
  const [heading, row] = screen.getAllByRole("row");
  expect(cells(heading)).toBe(2);
  expect(cells(row)).toBe(2);
});

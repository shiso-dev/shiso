import { beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { RecordData, ViewNode } from "../../lib/view-types";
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

it("a row whose bulk action is refused, by role or by state, is never selected", async () => {
  const rows = [
    { id: 1, name: "Free", actions: { adopt: { allowed: true } } },
    {
      id: 2,
      name: "State",
      actions: { adopt: { allowed: false, reason: "Taken." } },
    },
    {
      id: 3,
      name: "Role",
      actions: { adopt: { allowed: false, reason: "No.", hidden: true } },
    },
  ] as unknown as RecordData[];
  const set = vi.fn();
  render(
    <ListView
      node={
        {
          type: "list",
          key: "list",
          label: "Discovery",
          children: [
            { type: "field", key: "name", field: "name", label: "Name" },
          ],
        } as ViewNode
      }
      rows={rows}
      route="/discovery"
      ordering=""
      sort={() => undefined}
      open={() => undefined}
      prefetch={() => undefined}
      selection={{ rows: new Map(), set, action: "adopt" }}
    />,
  );
  const boxes = screen.getAllByRole<HTMLInputElement>("checkbox");
  expect(boxes.map((box) => box.disabled)).toEqual([false, false, true, true]);
  await userEvent.click(boxes[0]); // select all
  expect([...set.mock.lastCall![0].keys()]).toEqual(["1"]);
});

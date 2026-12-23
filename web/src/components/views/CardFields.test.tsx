import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import CardView from "./CardView";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));

function show(row: Record<string, unknown>, card: Record<string, unknown>) {
  render(
    <CardView
      {...({
        rows: [{ id: 1, ...row }],
        card,
        open: () => undefined,
        prefetch: () => undefined,
        node: { label: "Operations" },
        route: "/operations",
      } as unknown as Parameters<typeof CardView>[0])}
    />,
  );
}

it("shows the title, the secondary line and the time of a card", () => {
  show(
    {
      summary: "Update Acme ERP",
      who: "Sam",
      created_at: "2026-12-01T10:00:00Z",
    },
    {
      title: "summary",
      secondary: "who",
      time: "created_at",
      time_label: "Requested",
    },
  );
  expect(screen.getByText("Update Acme ERP")).toBeTruthy();
  expect(screen.getByText("Sam")).toBeTruthy();
  expect(screen.getByText(/Requested:/)).toBeTruthy();
});

it("shows a single status value of a record (a text, not a list) with its word", () => {
  show(
    { summary: "Update", status: "enrolled" },
    {
      title: "summary",
      statuses: "status",
      looks: {
        enrolled: { label: "Enrolled", tone: "success", icon: "check" },
      },
    },
  );
  expect(screen.getByText("Enrolled")).toBeTruthy();
});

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
        node: { label: "Projects" },
        route: "/projects",
      } as unknown as Parameters<typeof CardView>[0])}
    />,
  );
}

it("draws the look that the row sends for its own words", () => {
  show(
    {
      name: "Webshop",
      health: "2 with a problem",
      health_look: {
        label: "2 with a problem",
        tone: "danger",
        icon: "cross",
      },
    },
    { title: "name", statuses: "health", looks: {} },
  );
  expect(
    screen.getByText("2 with a problem").closest("[data-tone]"),
  ).toHaveProperty("dataset.tone", "danger");
});

it("draws a second value: with its widget, or as its plain word", () => {
  show(
    { name: "Live", kind: "production" },
    { title: "name", tag: "kind", tag_widget: "environment_type" },
  );
  expect(screen.getByText("Production")).toBeTruthy();
  show(
    { name: "Down", state: "open" },
    {
      title: "name",
      tag: "state",
      looks: { open: { label: "Open", tone: "danger", icon: "warning" } },
    },
  );
  expect(screen.getByText("Open").closest("[data-tone]")).toBeNull();
});

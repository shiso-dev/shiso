import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import CardView from "./CardView";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));

function show(statuses: string[]) {
  render(
    <CardView
      {...({
        rows: [{ id: 1, name: "P", statuses }],
        card: {
          title: "name",
          statuses: "statuses",
          looks: {
            unknown: {
              label: "Not checked yet",
              tone: "neutral",
              icon: "unknown",
            },
          },
        },
        open: () => undefined,
        prefetch: () => undefined,
        node: { label: "Projects" },
        route: "/projects",
      } as unknown as Parameters<typeof CardView>[0])}
    />,
  );
}
it("shows one dot per environment up to 8", () => {
  show(["unknown", "fresh", "unknown"]);
  expect(screen.getAllByRole("img")).toHaveLength(3);
});
it("summarises more than 8 as one dot per status with a count", () => {
  show(Array(29).fill("unknown"));
  expect(screen.getAllByRole("img")).toHaveLength(1);
  expect(screen.getByLabelText("29 not checked yet")).toBeTruthy();
  expect(screen.getByText("29 not checked yet")).toBeTruthy();
});

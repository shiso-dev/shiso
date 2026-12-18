import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { CollectionView, type CollectionProps } from "./CollectionView";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: unknown }) => (
    <a href="/">{children as never}</a>
  ),
}));
vi.mock("./ListView", () => ({
  ListView: () => <div data-testid="list-view" />,
}));

it("a collection view shows the list when the list is chosen, even if the model has a card view", async () => {
  const props = {
    card: {
      title: "name",
      secondary: "",
      statuses: "",
      count: "",
      count_label: "",
    },
    rows: [{ id: 1, name: "Acme" }],
    node: { label: "Projects" },
    route: "/projects",
    open: () => undefined,
    prefetch: () => undefined,
  } as unknown as Omit<CollectionProps, "view">;
  const { unmount } = render(<CollectionView {...props} view="list" />);
  await waitFor(() => expect(screen.getByTestId("list-view")).toBeTruthy());
  expect(document.querySelector("[data-grid=cards]")).toBeNull();
  unmount();
  render(<CollectionView {...props} view="card" />);
  await waitFor(() =>
    expect(document.querySelector("[data-grid=cards]")).not.toBeNull(),
  );
  expect(screen.queryByTestId("list-view")).toBeNull();
});

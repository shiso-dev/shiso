import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { fields } from "./Fields";
import "./RelatedRecords";

vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ state: {} }),
}));
vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: string }) => <a href="#">{children}</a>,
  useNavigate: () => vi.fn(),
}));
vi.mock("../../lib/use-open-create", () => ({
  useOpenCreate: () => vi.fn(),
}));
vi.mock("./RecordLink", () => ({
  RecordLink: ({ label }: { label: string }) => <a href="#">{label}</a>,
}));
vi.mock("@tanstack/react-query", () => ({
  queryOptions: (options: unknown) => options,
  useQueryClient: () => ({ getQueryState: () => undefined }),
  useQuery: () => ({
    data: { results: [{ id: 2, summary: "Echo test.", status: "queued" }] },
  }),
}));

it("names a row by the card's title when the field names no other", () => {
  const Widget = fields.get("related_records")!;
  render(
    <Widget
      node={
        {
          field: "id",
          route: "/operations",
          target_filter: "host",
          // the server sends the unset attribute as ""
          display_field: "",
          related: {
            endpoint: "/api/v1/operations",
            label: "Operations",
            card: {
              title: "summary",
              statuses: "status",
              time: "at",
              looks: {},
            },
          },
        } as never
      }
      record={{ id: 1 } as never}
      value={1}
    />,
  );
  expect(screen.getByRole("link", { name: "Echo test." })).toBeTruthy();
});

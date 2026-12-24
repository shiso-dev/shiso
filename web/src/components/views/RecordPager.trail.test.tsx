import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RecordPager } from "./RecordPager";

const navigate = vi.fn();
const earlier = { route: "/projects", index: 3 };
const project = { label: "Alpha ERP", href: "/projects/1" };
const list = { label: "Operations", href: "/operations" };
vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({
    pathname: "/operations/1",
    searchStr: "",
    href: "/operations/1",
    state: {
      recordTrail: {
        endpoint: "/api/v1/models/operations.operation/",
        route: "/operations",
        label: "Operations",
        listHref: "/operations",
        pageHref: "/operations",
        start: 0,
        index: 0,
        crumbs: [project, list],
      },
      breadcrumbs: [
        { ...project, recordTrail: earlier },
        list,
        { label: "a", href: "/operations/1" },
      ],
    },
  }),
  useNavigate: () => navigate,
}));
vi.mock("../PageFrame", () => ({ useRecordFrameHost: () => document.body }));
vi.mock("../../lib/services", () => ({
  useServices: () => ({ queryClient: new QueryClient() }),
}));
vi.mock("../../lib/prefetch", () => ({
  usePrefetch: () => ({ record: () => undefined }),
}));
vi.mock("../../lib/view-data", () => ({
  listQuery: () => ({
    queryKey: ["pager-trail-test"],
    queryFn: () => ({
      count: 2,
      next: null,
      previous: null,
      results: [
        { id: 1, name: "a" },
        { id: 2, name: "b" },
      ],
    }),
  }),
}));

it("keeps the pager of an earlier record when stepping to the next one", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RecordPager titleField="name" />
    </QueryClientProvider>,
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Next record" }),
  );
  const { breadcrumbs } = navigate.mock.calls[0][0].state;
  expect(breadcrumbs.map((crumb: { label: string }) => crumb.label)).toEqual([
    "Alpha ERP",
    "Operations",
    "b",
  ]);
  expect(breadcrumbs[0].recordTrail).toEqual(earlier);
});

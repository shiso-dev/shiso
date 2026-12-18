import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RecordPager } from "./RecordPager";

const navigate = vi.fn();
const trail = {
  endpoint: "/api/v1/models/agents.host/",
  route: "/hosts",
  label: "Servers",
  listHref: "/hosts",
  pageHref: "/hosts",
  start: 0,
  index: 0,
};
vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({
    pathname: "/hosts/1",
    search: { view: "workspace" },
    searchStr: "?view=workspace",
    href: "/hosts/1?view=workspace",
    state: {
      recordTrail: trail,
      breadcrumbs: [{ label: "Servers", href: "/hosts" }],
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
    queryKey: ["pager-test"],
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

it("keeps the workspace view when stepping to the next record", async () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RecordPager titleField="name" />
    </QueryClientProvider>,
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Next record" }),
  );
  const call = navigate.mock.calls[0][0];
  const search =
    typeof call.search === "function" ? call.search({}) : call.search;
  expect(String(call.to).startsWith("/hosts/2")).toBe(true);
  expect(
    search?.view ?? new URL(call.to, "http://x").searchParams.get("view"),
  ).toBe("workspace");
});

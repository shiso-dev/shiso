import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RecordPager } from "./RecordPager";

const navigate = vi.fn();
const line = { id: "all", list_label: "Environments", route: "/environments" };
const item = (id: string) => ({ id, name: id, route: `/resources/${id}` });
type Rows = object[];
let pages: Record<string, Rows> = {};
let trail = { index: 0, start: 0, pageHref: "/attention" };

vi.mock("@tanstack/react-router", () => ({
  useLocation: () => ({
    pathname: "/resources/1",
    searchStr: "",
    href: "/resources/1",
    state: {
      recordTrail: {
        ...trail,
        endpoint: "/api/v1/attention",
        route: "/attention",
        label: "Attention",
        listHref: "/attention",
        routeField: "route",
      },
    },
  }),
  useNavigate: () => navigate,
}));
vi.mock("../PageFrame", () => ({ useRecordFrameHost: () => document.body }));
vi.mock("../../lib/services", () => ({
  useServices: () => ({
    queryClient: new QueryClient(),
    startData: { page_size: 2 },
  }),
}));
vi.mock("../../lib/prefetch", () => ({
  usePrefetch: () => ({ path: () => undefined }),
}));
vi.mock("../../lib/view-data", () => ({
  listQuery: (_: string, search: string) => {
    const at = new URLSearchParams(search).get("cursor") ?? "1";
    return {
      queryKey: ["folded", at],
      // Three items and, on the second or third page, the line of several.
      queryFn: () => ({
        count: 4,
        folded: 1,
        next: pages[String(+at + 1)] ? `/x?cursor=${+at + 1}` : null,
        previous: pages[String(+at - 1)] ? `/x?cursor=${+at - 1}` : null,
        results: pages[at],
      }),
    };
  },
}));
afterEach(() => {
  cleanup();
  navigate.mockClear();
});

async function step(button: "Next record" | "Previous record") {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RecordPager titleField="name" />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: button }));
}

it("passes over the line of several on a page it reads, and counts without it", async () => {
  pages = { "1": [item("1"), item("2")], "2": [item("3"), line] };
  trail = { index: 1, start: 0, pageHref: "/attention" };
  await step("Next record");
  const { state } = navigate.mock.calls[0][0];
  expect(state.breadcrumbs.at(-1).label).toBe("3");
  expect([state.recordTrail.start, state.recordTrail.index]).toEqual([2, 0]);
  expect(screen.getByText("2 / 3")).toBeTruthy();
});

it("steps back from its page to the right position", async () => {
  pages = { "1": [item("1"), item("2")], "2": [item("3"), line] };
  trail = { index: 0, start: 2, pageHref: "/attention?cursor=2" };
  await step("Previous record");
  const { state } = navigate.mock.calls[0][0];
  expect(state.breadcrumbs.at(-1).label).toBe("2");
  expect([state.recordTrail.start, state.recordTrail.index]).toEqual([0, 1]);
});

it("ends at the last item when the line is alone on the page after it", async () => {
  pages = { "1": [item("1"), item("2")], "2": [item("3")], "3": [line] };
  trail = { index: 0, start: 2, pageHref: "/attention?cursor=2" };
  await step("Next record");
  expect(screen.getByText("3 / 3")).toBeTruthy();
  expect(
    screen
      .getByRole("button", { name: "Next record" })
      .getAttribute("aria-disabled"),
  ).toBe("true");
  expect(navigate).not.toHaveBeenCalled();
});

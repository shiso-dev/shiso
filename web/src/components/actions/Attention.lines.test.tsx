import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Attention from "./Attention";

const navigate = vi.fn();
let search = "";
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  useLocation: () => ({
    pathname: "/attention",
    searchStr: search,
    href: "/attention",
    state: {},
  }),
  Link: ({
    to,
    children,
    onClick,
  }: {
    to: string;
    children: unknown;
    onClick: React.MouseEventHandler;
  }) => (
    <a href={to} onClick={onClick}>
      {children as never}
    </a>
  ),
}));
afterEach(() => {
  vi.unstubAllGlobals();
  navigate.mockClear();
  search = "";
});

const ROWS = [
  {
    kind: "needs_separation",
    id: "4",
    label: "Shared service",
    detail: "Reason: too risky",
    status: "Needs separation",
    raised_at: "2026-12-20T10:00:00Z",
    route: "/resources/4",
    client: 3,
    client_name: "Acme Trading and 1 more",
    count: 1,
  },
  {
    kind: "unknown_environment",
    id: "all",
    label: "3 environments",
    status: "Not checked yet",
    raised_at: "2026-12-20T10:00:00Z",
    route: "/environments?filter=not_checked",
    client: null,
    client_name: "",
    count: 3,
    list_label: "Environments",
  },
];

function show() {
  const fetch = vi.fn(
    async (address: string | URL | Request) =>
      new Response(
        JSON.stringify(
          String(address).includes("attention")
            ? {
                count: 2,
                next: null,
                previous: null,
                results: ROWS,
                filters: [
                  { key: "needs_separation", label: "Needs separation" },
                ],
              }
            : { name: "Acme Trading" },
        ),
      ),
  );
  vi.stubGlobal("fetch", fetch);
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Attention />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return fetch;
}

it("links the client and says what is wrong under the name", async () => {
  show();
  const client = await screen.findByRole("link", {
    name: "Acme Trading and 1 more",
  });
  expect(client.getAttribute("href")).toBe("/clients/3");
  expect(screen.getByText("Reason: too risky")).toBeTruthy();
  expect(screen.queryByText("Kind")).toBeNull();
});

it("a line of several opens their list, under Attention", async () => {
  show();
  await userEvent.click(
    await screen.findByRole("link", { name: "3 environments" }),
  );
  const { to, search, state } = navigate.mock.calls.at(-1)![0];
  expect([to, search()]).toEqual(["/environments", { filter: "not_checked" }]);
  expect(state.recordTrail).toBeUndefined();
  expect(
    state.breadcrumbs.map((step: { label: string }) => step.label),
  ).toEqual(["Attention", "Environments"]);
});

it("sends the filters of the address and names them in the search box", async () => {
  search = "?filter=needs_separation&client=3&search=ac&search_field=client";
  const fetch = show();
  expect(
    await screen.findByRole("button", {
      name: "Remove filter: Needs separation",
    }),
  ).toBeTruthy();
  expect(
    await screen.findByRole("button", {
      name: "Remove filter: Client: Acme Trading",
    }),
  ).toBeTruthy();
  const asked = fetch.mock.calls.map(([address]) => String(address));
  expect(asked.join(" ; ")).toContain(
    "/api/v1/attention?ordering=urgency&search=ac&search_field=client&filter=needs_separation&client=3",
  );
});

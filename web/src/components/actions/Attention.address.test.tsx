import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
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
    href: `/attention${search}`,
    state: {},
  }),
  Link: ({
    to,
    state,
    children,
  }: {
    to: string;
    state?: { breadcrumbs?: { label: string; href: string }[] };
    children: unknown;
  }) => (
    <a href={to} data-crumbs={JSON.stringify(state?.breadcrumbs)}>
      {children as never}
    </a>
  ),
}));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  navigate.mockClear();
  search = "";
});

function show(previous: string | null = null) {
  const fetch = vi.fn(
    async (address: string | URL | Request) =>
      new Response(
        JSON.stringify(
          String(address).includes("attention")
            ? {
                count: 30,
                folded: 0,
                next: "/api/v1/attention?ordering=urgency&cursor=abc",
                previous,
                results: [
                  {
                    kind: "needs_separation",
                    id: "4",
                    label: "Shared service",
                    status: "Needs separation",
                    raised_at: "2026-12-20T10:00:00Z",
                    route: "/resources/4",
                    client: 3,
                    client_name: "Acme Trading",
                  },
                ],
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
const asked = () => {
  const { search } = navigate.mock.calls.at(-1)![0];
  return search();
};

it("the next page goes into the address", async () => {
  show();
  await userEvent.click(
    await screen.findByRole("button", { name: "Next page" }),
  );
  expect(asked()).toEqual({ cursor: "abc", start: "25" });
});

it("back on page one the address names no page", async () => {
  search = "?cursor=abc&start=25";
  show("/api/v1/attention?ordering=urgency&cursor=back");
  await userEvent.click(
    await screen.findByRole("button", { name: "Previous page" }),
  );
  expect(asked()).toEqual({});
});

it("reads the page its address names", async () => {
  search = "?cursor=abc&start=25";
  const fetch = show();
  await screen.findByRole("link", { name: "Shared service" });
  expect(fetch.mock.calls.map(([address]) => String(address)).join()).toContain(
    "/api/v1/attention?ordering=urgency&cursor=abc",
  );
});

it("a changed filter starts at page one", async () => {
  search = "?cursor=abc&start=25&filter=needs_separation";
  show();
  await userEvent.click(
    await screen.findByRole("button", {
      name: "Remove filter: Needs separation",
    }),
  );
  expect(asked()).toEqual({});
});

it("the client link leads back to this page of Attention", async () => {
  search = "?cursor=abc&start=25";
  show();
  const client = await screen.findByRole("link", { name: "Acme Trading" });
  expect(JSON.parse(client.dataset.crumbs!)).toEqual([
    { label: "Attention", href: "/attention?cursor=abc&start=25" },
    { label: "Acme Trading", href: "/clients/3" },
  ]);
});

it("on a phone status and client come before the time", async () => {
  show();
  await screen.findByRole("link", { name: "Shared service" });
  const order = [...document.querySelectorAll("tbody td")].map((cell) =>
    cell.getAttribute("data-phone-priority"),
  );
  // status, item, client, raised
  expect(order).toEqual(["2", "1", "2", "3"]);
});

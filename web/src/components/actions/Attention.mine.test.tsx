import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { exactTime } from "../../lib/local-time";
import Attention from "./Attention";

const navigate = vi.fn();
let address = "";
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  useRouter: () => ({}),
  useLocation: () => ({
    pathname: "/attention",
    searchStr: address,
    state: {},
  }),
  Link: ({ to, children }: { to: string; children: unknown }) => (
    <a href={to}>{children as never}</a>
  ),
}));
beforeEach(() => {
  address = "";
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  navigate.mockClear();
});

function show(at: string, results: object[] = []) {
  address = at;
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            count: results.length,
            next: null,
            previous: null,
            results,
            filters: [{ key: "failed_operation", label: "Failed" }],
          }),
        ),
    ),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Attention />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
}
const asked = () =>
  (
    navigate.mock.calls.at(-1)![0] as { search: () => Record<string, string> }
  ).search();
const chip = () =>
  screen.queryByRole("button", { name: "Remove filter: Urgent and mine" });
async function choose(name: string) {
  await userEvent.click(
    screen.getByRole("button", { name: "Search options" }),
  );
  await userEvent.click(await screen.findByRole("button", { name }));
}

it("offers Urgent and mine first among the filters, and keeps the others", async () => {
  show("?filter=failed_operation");
  await choose("Urgent and mine");
  expect(asked()).toEqual({ filter: "failed_operation", mine: "true" });
});

it("the chip explains itself and is removed alone", async () => {
  show("?mine=true&filter=failed_operation");
  expect(
    (await screen.findByText("Urgent and mine")).getAttribute("title"),
  ).toBe("Urgent, or waiting for your approval");
  await userEvent.click(chip()!);
  expect(asked()).toEqual({ filter: "failed_operation" });
});

it("says that nothing is urgent and offers everything", async () => {
  show("?mine=true");
  await screen.findByText(
    "Nothing urgent, and nothing waits for your approval.",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Show everything" }),
  );
  expect(asked()).toEqual({});
});

it("keeps the usual words where a search narrows too", async () => {
  show("?mine=true&search=x");
  await screen.findByText("Nothing matches this search.");
  expect(screen.queryByRole("button", { name: "Show everything" })).toBeNull();
});

it("a row without words of its own says who asked", async () => {
  const at = "2026-12-20T14:02:00Z";
  show("", [
    {
      kind: "failed_operation",
      id: "1",
      label: "Echo test",
      detail: "",
      status: "Failed",
      raised_at: at,
      route: "/operations/1",
      requested_by: "Anna",
      requested_at: at,
    },
  ]);
  await screen.findByText(`Requested by Anna, ${exactTime(new Date(at))}`);
});

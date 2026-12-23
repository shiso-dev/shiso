import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Attention from "./Attention";

const navigate = vi.fn();
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  useLocation: () => ({ pathname: "/attention", searchStr: "", state: {} }),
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
});

const ROW = {
  kind: "open_incident",
  id: "9",
  label: "Service down on A1 production",
  status: "Open incident",
  raised_at: "2026-12-20T10:00:00Z",
  route: "/incidents/9",
};

function show() {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            count: 1,
            next: null,
            previous: null,
            results: [ROW],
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

it("labels an open incident and its row opens the incident", async () => {
  show();
  expect(await screen.findByText("Open incident")).toBeTruthy();
  const link = await screen.findByRole("link", { name: ROW.label });
  expect(link.getAttribute("href")).toBe("/incidents/9");
  await userEvent.click(link);
  expect(navigate).toHaveBeenCalledWith(
    expect.objectContaining({ to: "/incidents/9" }),
  );
});

it("has the list search bar, and a search goes into the address", async () => {
  show();
  await screen.findByText("Open incident");
  await userEvent.type(
    screen.getByRole("combobox", { name: "Search this list" }),
    "down{Enter}",
  );
  const { search } = navigate.mock.calls.at(-1)![0] as {
    search: () => Record<string, string>;
  };
  expect(search()).toEqual({ search: "down" });
});

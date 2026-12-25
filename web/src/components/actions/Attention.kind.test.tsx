import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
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

function show(row: object = ROW) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            count: 1,
            next: null,
            previous: null,
            results: [row],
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

it("shows what is wrong in a column of its own, only when a row says it", async () => {
  show({ ...ROW, label: "Acme ERP / Production", detail: "Service stopped" });
  expect((await screen.findAllByText("Kind")).length).toBeGreaterThan(0);
  expect(screen.getByText("Service stopped")).toBeTruthy();
  expect(
    screen.getByRole("link", { name: "Acme ERP / Production" }),
  ).toBeTruthy();
});

it("has no Kind column when nothing fills it", async () => {
  show();
  await screen.findByText("Open incident");
  expect(screen.queryAllByText("Kind")).toEqual([]);
});

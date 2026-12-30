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
  useRouter: () => undefined,
  useLocation: () => ({ pathname: "/attention", searchStr: "", state: {} }),
  Link: ({ to, children }: { to: string; children: unknown }) => (
    <a href={to}>{children as never}</a>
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

it("shows the server's status wording and has the list search bar, whose term goes into the address", async () => {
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
  expect(await screen.findByText("Open incident")).toBeTruthy();
  await userEvent.type(
    screen.getByRole("combobox", { name: "Search this list" }),
    "down{Enter}",
  );
  const { search } = navigate.mock.calls.at(-1)![0] as {
    search: () => Record<string, string>;
  };
  expect(search()).toEqual({ search: "down" });
});

it("tells a screen reader the order the rows really come in", () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>(() => {})),
  );
  const services = createServices(startData);
  const { container } = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Attention />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  expect(container.querySelector("#attention-order")?.textContent).toBe(
    "Incidents and failures first, then what can wait, such as approvals and out-of-date data, then the rest. Within each group, production comes first, then what is critical, then the oldest.",
  );
});

it("has no search options to open, and says what a typed term will search", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>(() => {})),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Attention />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const box = screen.getByRole("combobox", { name: "Search this list" });
  expect(screen.queryByRole("button", { name: "Search options" })).toBeNull();
  await userEvent.click(box);
  expect(screen.queryByRole("dialog")).toBeNull();
  await userEvent.type(box, "down");
  expect(await screen.findByText(/Search all fields for/)).toBeTruthy();
});

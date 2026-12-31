import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import Attention from "./Attention";

vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  useRouter: () => undefined,
  useLocation: () => ({ pathname: "/attention", searchStr: "", state: {} }),
  Link: ({ to, children }: { to: string; children: unknown }) => (
    <a href={to}>{children as never}</a>
  ),
}));
// jsdom has no layout: every part is wider than its cell
beforeEach(() => {
  vi.spyOn(Element.prototype, "scrollWidth", "get").mockReturnValue(500);
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const ROW = {
  kind: "open_incident",
  id: "9",
  label: "The certificate expires within the next three days",
  detail: "Warning · Disk filling up",
  status: "Open incident",
  raised_at: "2026-12-20T10:00:00Z",
  route: "/incidents/9",
};

it("shows a cut item whole, its two lines apart, on keyboard focus", async () => {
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
  const link = await screen.findByRole("link", { name: ROW.label });
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.keyDown(document.body, { key: "Tab" });
  link.focus();
  const whole = `${ROW.label}\n${ROW.detail}`;
  const tip = await screen.findByRole("tooltip");
  expect(tip.textContent).toContain(whole); // the grid may put the row in focus first
  expect(link.closest("[title]")?.getAttribute("title")).toBe(whole);
  // the arrow keys put the focus on the whole row
  link.blur();
  link.closest("tr")!.focus();
  expect((await screen.findByRole("tooltip")).textContent).toContain(whole);
  (document.activeElement as HTMLElement).blur();
  await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
});

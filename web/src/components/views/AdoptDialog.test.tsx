import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import AdoptDialog from "./AdoptDialog";

vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => vi.fn(),
  useRouter: () => undefined,
  Link: ({ to, children }: { to: string; children: unknown }) => (
    <a href={to}>{children as never}</a>
  ),
}));

it("keeps Next disabled, with the reason, while nothing is chosen", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>(() => {})),
  );
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AdoptDialog project={{ id: 1 }} close={vi.fn()} done={vi.fn()} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const next = screen.getByRole("button", { name: "Next" });
  expect(next.getAttribute("aria-disabled")).toBe("true");
  const reason = document.getElementById(
    next.getAttribute("aria-describedby") ?? "",
  );
  expect(reason?.textContent).toBe("Choose at least one found database.");
  next.focus();
  await userEvent.keyboard("{Enter}");
  expect(screen.queryByText("A new environment")).toBeNull();
  expect(screen.getByRole("searchbox")).toBeTruthy();
});

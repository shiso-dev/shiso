import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import ServiceAccounts from "./ServiceAccounts";

const SECRET = "shiso_secret_value_0123456789";
function mount(accounts: unknown[]) {
  const services = createServices(startData);
  services.data.read = vi.fn(async (path: string) => {
    if (path.includes("accounts.apitoken"))
      return {
        results: [
          {
            id: 5,
            prefix: "shiso_se",
            created_at: "2026-11-10T00:00:00Z",
            expires_at: "2027-02-08T00:00:00Z",
            last_used_at: null,
            revoked_at: null,
            actions: { revoke: { allowed: true } },
          },
        ],
      };
    if (path.includes("accounts.serviceaccount")) return { results: accounts };
    return { results: [{ id: 1, display_name: "Owner" }] };
  }) as never;
  services.data.write = vi.fn(async () => ({ token: SECRET })) as never;
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <ServiceAccounts />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { ...view, user: userEvent.setup() };
}
const account = {
  id: 9,
  username: "svc-ci",
  is_active: true,
  date_joined: "2026-11-10T00:00:00Z",
  service_account_owner: 1,
  actions: { deactivate: { allowed: true } },
};
it("says what a service account is when there are none", async () => {
  mount([]);
  expect(await screen.findByText(/No service accounts yet/)).toBeTruthy();
});
it("shows a token secret once: it is gone from the page after Done", async () => {
  const { user, container } = mount([account]);
  await user.click(await screen.findByRole("button", { name: "Tokens" }));
  await user.click(await screen.findByRole("button", { name: "Issue token" }));
  await user.click(await screen.findByRole("button", { name: "Issue" }));
  const field = (await screen.findByRole("textbox", {
    name: "Token",
  })) as HTMLInputElement;
  expect(field.value).toBe(SECRET);
  await user.keyboard("{Escape}");
  expect(screen.getByRole("dialog")).toBeTruthy(); // only Done and the cross close it
  await user.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(container.ownerDocument.body.innerHTML).not.toContain(SECRET);
});
it("has no accessibility violations", async () => {
  const { user, container } = mount([account]);
  await user.click(await screen.findByRole("button", { name: "Tokens" }));
  await screen.findByRole("region", { name: "Tokens" });
  expect((await axe.run(container)).violations).toEqual([]);
});
it("marks Name and Owner as required", async () => {
  const { user } = mount([]);
  await user.click(
    await screen.findByRole("button", { name: "New service account" }),
  );
  const dialog = await screen.findByRole("dialog");
  for (const label of ["Name", "Owner"]) {
    const term = [...dialog.querySelectorAll("dt")].find((dt) =>
      dt.textContent?.startsWith(label),
    );
    expect(term?.textContent).toContain("*");
  }
});

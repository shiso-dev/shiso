import { expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import ApiTokens from "./ApiTokens";

const SECRET = "shiso_secret_value_0123456789";
const token = {
  id: 5,
  prefix: "ab12cd34",
  created_at: "2026-11-10T00:00:00Z",
  expires_at: "2027-02-08T00:00:00Z",
  last_used_at: null,
  revoked_at: null,
  actions: { revoke: { allowed: true } },
};

function mount(tokens: unknown[] = [token], active = true) {
  const services = createServices(startData);
  const read = vi.fn(async () => ({ results: tokens }));
  const write = vi.fn(async () => ({ token: SECRET }));
  services.data.read = read as never;
  services.data.write = write as never;
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <ApiTokens
            value={9}
            record={{ id: 9, name: "svc-ci", is_active: active }}
            node={{} as never}
          />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { ...view, services, read, write, user: userEvent.setup() };
}

it("lists the tokens of the account and revokes one", async () => {
  const { user, read, write, container } = mount();
  const table = await screen.findByRole("region", { name: "Tokens" });
  expect(read).toHaveBeenCalledWith(
    expect.stringContaining("accounts.apitoken/?service_account=9"),
  );
  for (const words of ["ab12cd34…", "10 Nov 2026", "Never", "Active"])
    expect(within(table).getByText(words)).toBeTruthy();
  expect((await axe.run(container)).violations).toEqual([]);
  await user.click(within(table).getByRole("button", { name: "Revoke" }));
  const dialog = await screen.findByRole("dialog", { name: "Revoke token?" });
  await user.click(within(dialog).getByRole("button", { name: "Revoke" }));
  await waitFor(() =>
    expect(write).toHaveBeenCalledWith(
      expect.stringContaining("accounts.apitoken/5"),
      "DELETE",
    ),
  );
});

it("shows a new token once, also while the list is read again", async () => {
  const { user, services, read, container } = mount([]);
  expect(await screen.findByText("No tokens yet.")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Issue token" }));
  await user.click(await screen.findByRole("button", { name: "Issue" }));
  const field = (await screen.findByRole("textbox", {
    name: "Token",
  })) as HTMLInputElement;
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
  expect(field.value).toBe(SECRET);
  const cached = services.queryClient
    .getQueryCache()
    .getAll()
    .map((query) => query.state.data);
  expect(JSON.stringify(cached)).not.toContain(SECRET);
  await user.keyboard("{Escape}");
  expect(screen.getByRole("dialog")).toBeTruthy(); // only Done and the cross close it
  const leaving = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(leaving);
  expect(leaving.defaultPrevented).toBe(true); // the browser asks before the token is lost
  await user.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(container.ownerDocument.body.innerHTML).not.toContain(SECRET);
  expect(window.location.href + JSON.stringify(history.state)).not.toContain(
    SECRET,
  );
});

it("offers no token for an inactive account", async () => {
  mount([], false);
  expect(await screen.findByText("No tokens yet.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Issue token" })).toBeNull();
});

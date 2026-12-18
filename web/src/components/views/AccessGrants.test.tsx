import { expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import AccessGrants from "./AccessGrants";

const lines = [
  {
    id: 7,
    role_name: "Developer",
    scope_label: "Acme Trading (client)",
    expires_at: null,
    actions: { delete: { allowed: true } },
  },
  {
    id: 8,
    role_name: "Administrator",
    scope_label: "Everything",
    expires_at: null,
    actions: {
      delete: { allowed: false, reason: "This is the last administrator." },
    },
  },
];
function mount() {
  const services = createServices(startData);
  const write = vi.fn(async () => ({}));
  services.data.write = write as never;
  services.data.read = vi.fn(async () => ({ results: [] })) as never;
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <AccessGrants
            value={lines}
            record={{ id: 3, display_name: "Amina" }}
            node={{} as never}
          />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { ...view, write, user: userEvent.setup() };
}
it("lists the lines and explains a Revoke that is refused", async () => {
  const { user, write } = mount();
  expect(screen.getAllByRole("row")).toHaveLength(3);
  const refused = screen.getAllByRole("button", { name: "Revoke" })[1];
  expect(refused.getAttribute("aria-disabled")).toBe("true");
  expect(refused.getAttribute("aria-describedby")).toBeTruthy();
  expect(screen.getByText("This is the last administrator.")).toBeTruthy();
  await user.click(refused);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(write).not.toHaveBeenCalled();
});
it("asks before revoking, closes on Escape and revokes on confirm", async () => {
  const { user, write } = mount();
  await user.click(screen.getAllByRole("button", { name: "Revoke" })[0]);
  await screen.findByRole("dialog", { name: "Revoke Developer access?" });
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(write).not.toHaveBeenCalled();
  await user.click(screen.getAllByRole("button", { name: "Revoke" })[0]);
  const again = await screen.findByRole("dialog");
  await user.click(within(again).getByRole("button", { name: "Revoke" }));
  await waitFor(() =>
    expect(write).toHaveBeenCalledWith(
      "/api/v1/models/accounts.grant/7",
      "DELETE",
    ),
  );
});
it("has no accessibility violations", async () => {
  const { container } = mount();
  expect((await axe.run(container)).violations).toEqual([]);
});

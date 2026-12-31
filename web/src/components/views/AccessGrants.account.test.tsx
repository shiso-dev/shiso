import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import AccessGrants from "./AccessGrants";

it("names a service account, which has no display name, in both windows", async () => {
  const services = createServices(startData);
  services.data.read = vi.fn(async () => ({ results: [] })) as never;
  const line = {
    id: 7,
    role_name: "Developer",
    scope_label: "Acme (client)",
    user_display_name: "svc-ci",
    expires_at: null,
    actions: { delete: { allowed: true } },
  };
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AccessGrants
          value={[line]}
          record={{ id: 9, name: "svc-ci" }}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Grant access" }));
  expect(
    await screen.findByRole("dialog", { name: "Grant access to svc-ci" }),
  ).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "Revoke" }));
  const ask = await screen.findByRole("dialog", {
    name: "Revoke Developer access?",
  });
  expect(ask.textContent).toContain("svc-ci loses the Developer role for");
});

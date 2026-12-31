import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import AccessGrants from "./AccessGrants";

// What Revoke says for a line that lets the person add, and for one that does not.
const STAYS = "Access to what they added stays on its own line until revoked.";

async function revoke(level: string, more: Record<string, unknown> = {}) {
  const services = createServices(startData);
  const line = {
    id: 7,
    role: "developer",
    role_name: "Developer",
    user_display_name: "Omar",
    scope_label: "Only what they add",
    only_added: true,
    expires_at: null,
    actions: { delete: { allowed: true } },
    ...more,
  };
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AccessGrants
          value={[line]}
          record={{
            id: 3,
            permissions: [
              {
                capability: "add_clients",
                lines: [{ grant: 7, effective_level: level }],
              },
            ],
          }}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
  return screen.getByRole("dialog").textContent;
}

it("says that what was added stays", async () => {
  const words = await revoke("all");
  expect(words).toContain("can no longer add clients and projects");
  expect(words).toContain(STAYS);
});

it("says it too for a line with a place", async () => {
  const words = await revoke("all", {
    only_added: false,
    scope_label: "Acme (client)",
  });
  expect(words).toContain("loses the Developer role for Acme (client)");
  expect(words).toContain(STAYS);
});

it("says nothing of it for a line that does not allow adding", async () => {
  const words = await revoke("none");
  expect(words).toContain("loses the Developer role on this line");
  expect(words).not.toContain(STAYS);
});

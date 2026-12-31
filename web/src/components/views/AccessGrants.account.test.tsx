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

function open(answer: () => Promise<Response>) {
  const services = createServices(startData);
  vi.stubGlobal("fetch", vi.fn(answer));
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AccessGrants
          value={[]}
          record={{ id: 9, name: "svc-ci" }}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const user = userEvent.setup();
  return user.click(screen.getByRole("button", { name: "Grant access" }));
}
const role = () => screen.findByRole("button", { name: /Role$/ });

it("says that the roles are still being read, and does not open", async () => {
  await open(() => new Promise<Response>(() => {}));
  const list = (await role()) as HTMLButtonElement;
  expect(list.textContent).toContain("Loading…");
  expect(list.disabled).toBe(true);
  vi.unstubAllGlobals();
});

it("says why the roles did not load, and stops saying Loading", async () => {
  await open(async () => new Response("{}", { status: 404 }));
  expect(
    await screen.findByText(/We cannot find that/, {}, { timeout: 10_000 }),
  ).toBeTruthy();
  expect((await role()).textContent).not.toContain("Loading…");
  vi.unstubAllGlobals();
}, 15_000);

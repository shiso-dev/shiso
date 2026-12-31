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

it("does not take a click on the roles while they are still being read", async () => {
  await open(() => new Promise<Response>(() => {}));
  expect(((await role()) as HTMLButtonElement).disabled).toBe(true);
  vi.unstubAllGlobals();
});

it("says why the roles did not load", async () => {
  await open(async () => new Response("{}", { status: 404 }));
  expect(
    await screen.findByText(/We cannot find that/, {}, { timeout: 10_000 }),
  ).toBeTruthy();
  vi.unstubAllGlobals();
}, 15_000);

const ROLES = {
  results: [
    { key: "administrator", name: "Administrator" },
    { key: "developer", name: "Developer" },
  ],
};

function show(record: Record<string, unknown>, value: unknown[] = []) {
  const services = createServices(startData);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json(ROLES)),
  );
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AccessGrants
          value={value}
          record={{ id: 9, ...record }}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return userEvent.setup();
}

it.each([
  [{ name: "svc-ci", service_account_owner: 2, is_active: true }, 0],
  [{ username: "omar", is_active: true }, 1],
])(
  "offers the administrator role to a person only",
  async (record, offered) => {
    const user = show(record);
    await user.click(screen.getByRole("button", { name: "Grant access" }));
    await user.click(await screen.findByRole("button", { name: /Role$/ }));
    expect(
      await screen.findByRole("option", { name: "Developer" }),
    ).toBeTruthy();
    expect(
      screen.queryAllByRole("option", { name: "Administrator" }),
    ).toHaveLength(offered);
    vi.unstubAllGlobals();
  },
);

it("offers no new access to an inactive account, and keeps Revoke", () => {
  const line = {
    id: 7,
    role_name: "Developer",
    scope_label: "Acme (client)",
    expires_at: null,
    actions: { delete: { allowed: true } },
  };
  show({ service_account_owner: 2, is_active: false }, [line]);
  expect(screen.queryByRole("button", { name: "Grant access" })).toBeNull();
  expect(screen.getByRole("button", { name: "Revoke" })).toBeTruthy();
});

it("gives nothing new to a service account whose owner is inactive", () => {
  show({ service_account_owner: 2, is_active: true, status: "Owner inactive" });
  expect(screen.queryByRole("button", { name: "Grant access" })).toBeNull();
});

it("still offers access to an inactive person", () => {
  show({ username: "omar", is_active: false });
  expect(screen.getByRole("button", { name: "Grant access" })).toBeTruthy();
});

it("marks access that has expired", () => {
  const line = {
    id: 7,
    role_name: "Developer",
    scope_label: "Acme (client)",
    expires_at: "2026-11-12T12:00:00Z",
    expired: true,
    actions: { delete: { allowed: true } },
  };
  show({ username: "omar", is_active: true }, [line]);
  expect(screen.getByText("Expired")).toBeTruthy();
});

it("does not say that expired access is lost now", async () => {
  const line = {
    id: 7,
    role_name: "Developer",
    scope_label: "Acme (client)",
    expires_at: "2026-11-12T12:00:00Z",
    expired: true,
    actions: { delete: { allowed: true } },
  };
  const user = show({ username: "omar", is_active: true }, [line]);
  await user.click(screen.getByRole("button", { name: "Revoke" }));
  const ask = await screen.findByRole("dialog");
  expect(ask.textContent).toContain(
    "This access has already expired. Revoke removes it from the list.",
  );
  expect(ask.textContent).not.toContain("straight away");
});

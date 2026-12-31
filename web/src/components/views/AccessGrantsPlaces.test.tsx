import { afterEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import AccessGrants from "./AccessGrants";

// The place of an access line may be "Only what they add", for every role but Administrator.
afterEach(() => vi.unstubAllGlobals());

function mount() {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            results: [
              { key: "functional_consultant", name: "Functional consultant" },
              { key: "administrator", name: "Administrator" },
            ],
          }),
        ),
    ),
  );
  const services = createServices(startData);
  const write = vi.fn(async () => ({}));
  services.data.write = write as never;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <AccessGrants
          value={[]}
          record={{ id: 3, display_name: "Amina" }}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { write, user: userEvent.setup() };
}

async function choose(
  user: ReturnType<typeof userEvent.setup>,
  field: string,
  option: string,
) {
  await user.click(
    screen.getByRole("button", { name: new RegExp(`${field}$`) }),
  );
  await user.click(await screen.findByRole("option", { name: option }));
}

it("grants a role for only what the person adds, with no record to pick", async () => {
  const { user, write } = mount();
  await user.click(screen.getByRole("button", { name: "Grant access" }));
  await choose(user, "Role", "Functional consultant");
  await choose(user, "Limited to", "Only what they add");
  expect(
    screen.queryByRole("button", { name: /(Client|Project|Environment)$/ }),
  ).toBeNull();
  const dialog = screen.getByRole("dialog");
  const confirm = Array.from(dialog.querySelectorAll("button")).find(
    (button) => button.textContent === "Grant access",
  )!;
  await user.click(confirm);
  await waitFor(() =>
    expect(write).toHaveBeenCalledWith(
      "/api/v1/models/accounts.grant/",
      "POST",
      {
        user: 3,
        role: "functional_consultant",
        only_added: true,
      },
    ),
  );
});

it("offers no such place for the Administrator role", async () => {
  const { user } = mount();
  await user.click(screen.getByRole("button", { name: "Grant access" }));
  await choose(user, "Role", "Functional consultant");
  await user.click(screen.getByRole("button", { name: /Limited to$/ }));
  expect(
    await screen.findByRole("option", { name: "Only what they add" }),
  ).toBeTruthy();
  await user.keyboard("{Escape}");
  await choose(user, "Role", "Administrator");
  expect(screen.queryByRole("button", { name: /Limited to$/ })).toBeNull();
});

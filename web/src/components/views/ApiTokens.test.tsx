import { expect, it, vi } from "vitest";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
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
  status: "Active",
  status_look: { label: "Active", tone: "success", icon: "check" },
  actions: { revoke: { allowed: true } },
};

function mount(
  tokens: unknown[] = [token],
  active = true,
  { count = tokens.length, grants = [{ id: 1 }] as unknown[] } = {},
) {
  const services = createServices(startData);
  const read = vi.fn(async () => ({ results: tokens, count }));
  const write = vi.fn(async () => ({
    token: SECRET,
    expires_at: "2027-03-31T12:00:00Z",
  }));
  services.data.read = read as never;
  services.data.write = write as never;
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <ApiTokens
            value={9}
            record={{ id: 9, name: "svc-ci", is_active: active, grants }}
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
  const ask = await screen.findByRole("dialog", {
    name: "Close without copying the token?",
  });
  await user.click(within(ask).getByRole("button", { name: "Close anyway" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() =>
    expect(document.activeElement?.textContent).toBe("Issue token"),
  );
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

async function issue(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Issue token" }));
  await user.click(await screen.findByRole("button", { name: "Issue" }));
  return (await screen.findByRole("textbox", {
    name: "Token",
  })) as HTMLTextAreaElement;
}

it("says how to use the token, until when, and shows it on lines", async () => {
  const { user } = mount([]);
  const field = await issue(user);
  expect(field.tagName).toBe("TEXTAREA"); // a phone shows all of it
  const said = screen.getByRole("dialog").textContent;
  expect(said).toContain("Authorization: Bearer <token>");
  expect(said).toContain("If you lose it, revoke it and issue a new one.");
  expect(said).toContain("Works until 31 Mar 2027.");
});

it("asks before an uncopied token is gone, and not after a copy", async () => {
  const { user } = mount([]);
  await issue(user);
  await user.click(screen.getByRole("button", { name: "Done" }));
  const ask = await screen.findByRole("dialog", {
    name: "Close without copying the token?",
  });
  await user.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("textbox", { name: "Token" })).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Copy token" }));
  await screen.findByRole("button", { name: "Copied" });
  await user.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("draws the status the server sends, not one of its own", async () => {
  const look = { label: "Owner inactive", tone: "neutral", icon: "cross" };
  mount([{ ...token, status: "Owner inactive", status_look: look }]);
  expect(await screen.findByText("Owner inactive")).toBeTruthy();
  expect(screen.queryByText("Active")).toBeNull();
});

it("reads the newest tokens first and says when there are more", async () => {
  const { read } = mount([token], true, { count: 130 });
  expect(await screen.findByText("1 of 130")).toBeTruthy();
  expect(read).toHaveBeenCalledWith(expect.stringContaining("&ordering=-id"));
});

it("says that an account without access has none yet", async () => {
  mount([], true, { grants: [] });
  expect(
    await screen.findByText(
      "This account has no access yet. Give it a role under Access.",
    ),
  ).toBeTruthy();
});

it("still asks after only a part of the token was copied", async () => {
  const { user } = mount([]);
  const field = await issue(user);
  field.setSelectionRange(0, 10);
  fireEvent.copy(field);
  await user.click(screen.getByRole("button", { name: "Done" }));
  const ask = await screen.findByRole("dialog", {
    name: "Close without copying the token?",
  });
  await user.click(within(ask).getByRole("button", { name: "Cancel" }));
  field.setSelectionRange(0, field.value.length);
  fireEvent.copy(field);
  await user.click(screen.getByRole("button", { name: "Done" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata, ViewNode } from "../../lib/view-types";
import { FieldValue } from "./Fields";

// A channel-shaped form: Kind chosen once, a webhook group that depends on it, model defaults.
const field = (name: string, label: string, extra: Partial<ViewNode> = {}) =>
  ({ type: "field", key: name, field: name, label, ...extra }) as ViewNode;
const metadata: ViewMetadata = {
  hash: "alert-forms",
  create: { allowed: true },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Clients",
    children: [field("name", "Name"), field("active", "Active")],
  },
  form: {
    type: "form",
    key: "form",
    label: "Client",
    title: "name",
    children: [
      {
        type: "header",
        key: "header",
        label: "Header",
        children: [
          { type: "button", key: "edit", action: "edit", label: "Edit client" },
        ],
      },
      {
        type: "group",
        key: "main",
        label: "Main",
        children: [
          field("name", "Name", { input: { type: "text", required: true } }),
          field("kind", "Kind", {
            visible: ["!", ["id", "!=", "new"]],
            input: {
              type: "select",
              required: true,
              choices: [
                { value: "email", label: "Email" },
                { value: "webhook", label: "Signed webhook" },
              ],
            },
          }),
          field("kind_label", "Kind", { visible: ["!", ["id", "=", "new"]] }),
          field("active", "Active", {
            input: { type: "checkbox", required: false, default: true },
          }),
        ],
      },
      {
        type: "group",
        key: "webhook",
        label: "Webhook settings",
        visible: ["!", ["kind", "!=", "webhook"]],
        children: [
          field("url", "Address", { input: { type: "text", required: false } }),
          field("timeout", "Timeout (seconds)", {
            input: { type: "number", required: false, default: 10 },
          }),
        ],
      },
    ],
  },
};
const saved = {
  id: 1,
  name: "Partner hook",
  kind: "webhook",
  kind_label: "Signed webhook",
  active: false,
  url: "https://example.com/hook",
  timeout: 10,
  actions: { edit: { allowed: true } },
};
beforeAll(warmViews, 60_000);
beforeEach(() =>
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      const value = url.pathname.includes("/view-preferences/")
        ? { columns: ["name"] }
        : url.pathname.includes("/views/")
          ? metadata
          : saved;
      return new Response(JSON.stringify(value));
    }),
  ),
);
afterEach(() => vi.unstubAllGlobals());
const mount = (path: string) =>
  render(
    <App
      startData={startData}
      router={makeRouter(createMemoryHistory({ initialEntries: [path] }))}
    />,
  );

it("shows a boolean as a read-only checkbox, never as nothing", () => {
  const node = field("active", "Active");
  const { unmount } = render(
    <FieldValue node={node} record={{ id: 1, active: true }} />,
  );
  expect(
    (screen.getByRole("checkbox", { name: "Yes" }) as HTMLInputElement).checked,
  ).toBe(true);
  unmount();
  render(<FieldValue node={node} record={{ id: 1, active: false }} />);
  expect(
    (screen.getByRole("checkbox", { name: "No" }) as HTMLInputElement).checked,
  ).toBe(false);
});

it("starts a new record with the model's defaults", async () => {
  mount("/clients/new");
  const active = await screen.findByRole("checkbox", { name: "Active" });
  expect((active as HTMLInputElement).checked).toBe(true);
});

it("shows and hides the webhook group as Kind changes in a new record", async () => {
  const user = userEvent.setup();
  mount("/clients/new");
  await screen.findByRole("checkbox", { name: "Active" });
  expect(screen.queryByLabelText("Address")).toBeNull();
  await user.click(screen.getByRole("button", { name: /Kind/ }));
  await user.click(
    await screen.findByRole("option", { name: "Signed webhook" }),
  );
  expect(await screen.findByLabelText("Address")).toBeTruthy();
  expect(
    (screen.getByLabelText("Timeout (seconds)") as HTMLInputElement).value,
  ).toBe("10");
  await user.click(screen.getByRole("button", { name: /Kind/ }));
  await user.click(await screen.findByRole("option", { name: "Email" }));
  expect(screen.queryByLabelText("Address")).toBeNull();
});

it("keeps Kind as plain text once the record is saved, also while editing", async () => {
  const user = userEvent.setup();
  mount("/clients/1");
  await screen.findByText("Signed webhook");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await screen.findByLabelText("Address");
  expect(screen.queryByRole("button", { name: /Kind/ })).toBeNull();
  expect(screen.getByText("Signed webhook")).toBeTruthy();
});

it("opens the Rules list at the old Alerts address", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/alerts"] }),
  );
  render(<App startData={startData} router={router} />);
  await waitFor(() =>
    expect(router.state.location.pathname).toBe("/alert-rules"),
  );
});

it("reads a list of words as one line", () => {
  render(
    <FieldValue
      node={field("secrets_set", "Secrets stored")}
      record={{ id: 1, secrets_set: ["signing_secret", "x-team"] }}
    />,
  );
  expect(screen.getByText("signing_secret, x-team")).toBeTruthy();
});

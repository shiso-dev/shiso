// The tab Settings, further cases: reading and editing look the same, a new record has no tab, a
// subject leads to its page, and what decides over an own value stands below it.
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { StartData } from "../../api/start-data";
import type { ViewMetadata, ViewNode } from "../../lib/view-types";

const SPEED = "backup__upload_limit";
const NIGHTLY = "sample__nightly";
const NOTE = "A server's own value counts first.";

const own = (
  name: string,
  label: string,
  input: Record<string, unknown>,
  setting: Record<string, unknown> = {},
) =>
  ({
    type: "field",
    key: name,
    field: name,
    label,
    input,
    setting: {
      default: "",
      default_text: "",
      minimum: null,
      maximum: null,
      warning: "",
      note: "",
      ...setting,
    },
  }) as unknown as ViewNode;

const metadata = {
  hash: "own-values-review",
  create: { allowed: true },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: { type: "list", key: "list", label: "Clients", children: [] },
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
        key: "details",
        label: "Client",
        children: [
          {
            type: "field",
            key: "name",
            field: "name",
            label: "Name",
            input: { type: "text" },
          },
        ],
      },
      {
        type: "tab",
        key: "people",
        label: "People",
        children: [
          {
            type: "field",
            key: "city",
            field: "city",
            block: true,
            label: "City",
            input: { type: "text" },
          },
        ],
      },
      {
        type: "tab",
        key: "settings",
        label: "Settings",
        children: [
          {
            type: "group",
            key: "settings.backups",
            label: "Backups",
            children: [
              own(
                SPEED,
                "Upload speed",
                { type: "text", inputmode: "numeric", required: false },
                { note: NOTE },
              ),
              own(NIGHTLY, "Nightly", { type: "checkbox", required: false }),
            ],
          },
        ],
      },
    ],
  },
} as unknown as ViewMetadata;

const withPage: StartData = {
  ...startData,
  navigation: {
    ...startData.navigation,
    apps: [
      ...startData.navigation.apps,
      {
        key: "settings",
        label: "Settings",
        items: [
          {
            key: "backups",
            label: "Backups",
            route: "/settings/backups",
            action: {
              type: "client",
              tag: "settings_section",
              parameters: { section: "backups" },
            },
          },
        ],
      },
    ],
  },
};

beforeAll(warmViews, 60_000);
afterEach(() => vi.unstubAllGlobals());

async function open(
  values: Record<string, string>,
  speed: string | null = "500",
  start = startData,
  address = "/clients/1#tab=settings",
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      return new Response(
        JSON.stringify(
          url.pathname.includes("/view-preferences/")
            ? { columns: ["name"] }
            : url.pathname.includes("/views/")
              ? metadata
              : {
                  id: 1,
                  name: "Client 1",
                  [SPEED]: null,
                  [NIGHTLY]: null,
                  ...values,
                  inherited_settings: {
                    [SPEED]: { value: speed, source: null },
                    [NIGHTLY]: {
                      value: "true",
                      source: { level: "client", id: "2", name: "Acme" },
                    },
                  },
                  actions: { edit: { allowed: true } },
                },
        ),
      );
    }),
  );
  render(
    <App
      startData={start}
      router={makeRouter(createMemoryHistory({ initialEntries: [address] }))}
    />,
  );
  await screen
    .findByRole("textbox", { name: "Name" }, { timeout: 5000 })
    .catch(() => screen.findByRole("tabpanel", {}, { timeout: 5000 }));
  return userEvent.setup();
}
const said = () => screen.getByRole("tabpanel").textContent!;
const press = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByRole("button", { name: "Edit" }));
  await screen.findByRole("textbox", { name: "Upload speed" });
};

it("names the source below the value, reading and editing alike", async () => {
  const user = await open({});
  expect(said()).toContain("From Acme");
  await press(user);
  expect(said()).toContain("From Acme");
  // the closed selection says the value; the source is named in its open list and below it
  const closed = screen.getByRole("button", { name: /^(?!Help:).*Nightly/ });
  expect(closed.textContent).toBe("Yes");
});

it("says that the inherited value is unknown under an own one", async () => {
  await open({ [SPEED]: "45" }, null);
  expect(said()).toContain("Inherited: unknown");
  expect(said()).not.toContain("cannot tell");
});

it("says below an own value what counts before it", async () => {
  await open({ [SPEED]: "45" });
  expect(said()).toContain(NOTE);
});

it("does not say it where there is no own value", async () => {
  await open({});
  expect(screen.queryByText(NOTE)).toBeNull();
});

it("leads from a subject to its page in Settings", async () => {
  await open({}, "500", withPage);
  const panel = within(screen.getByRole("tabpanel"));
  const link = panel.getByRole("link", { name: "Backups" });
  expect(link.getAttribute("href")).toBe("/settings/backups");
});

it("has a plain heading for whoever may not open that page", async () => {
  await open({});
  const panel = within(screen.getByRole("tabpanel"));
  expect(panel.queryByRole("link", { name: "Backups" })).toBeNull();
  expect(panel.getByRole("heading", { name: "Backups" })).toBeTruthy();
});

it("has no tab Settings on a new record", async () => {
  await open({}, "500", startData, "/clients/new");
  expect(screen.getByRole("tab", { name: "People" })).toBeTruthy();
  expect(screen.queryByRole("tab", { name: "Settings" })).toBeNull();
});

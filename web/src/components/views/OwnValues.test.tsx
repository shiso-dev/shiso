// The tab Settings of a record: an inherited value is grey and named, a typed one counts here,
// emptying goes back. Drawn from what the server says; the values and names are made up.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata, ViewNode } from "../../lib/view-types";

const DAYS = "backup__enterprise_notice_days";
const SPEED = "backup__upload_limit";
const NIGHTLY = "sample__nightly";
const PERIOD = "sample__period";
const WARNING = "Outside the suggested range (7 to 90). You can still save it.";
const NUMBER = { type: "text", inputmode: "numeric", required: false };
const LINE =
  "Grey values come from Settings. Empty a field to use its grey value again.";

/** A field node of a setting: a field with `setting`, what the page in Settings says of it. */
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
    help: `What ${label} does.`,
    input,
    setting: {
      default: "",
      default_text: "",
      minimum: null,
      maximum: null,
      warning: "",
      ...setting,
    },
  }) as unknown as ViewNode;
const group = (key: string, label: string, children: ViewNode[]) =>
  ({ type: "group", key, label, children }) as unknown as ViewNode;
const name = {
  type: "field",
  key: "name",
  field: "name",
  label: "Name",
  input: { type: "text" },
} as unknown as ViewNode;
const city = {
  type: "field",
  key: "city",
  field: "city",
  label: "City",
  input: { type: "text" },
} as unknown as ViewNode;

const metadata: ViewMetadata = {
  hash: "own-values",
  create: { allowed: true },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Clients",
    children: [{ type: "field", key: "name", field: "name", label: "Client" }],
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
      group("details", "Client", [name]),
      {
        type: "tab",
        key: "people",
        label: "People",
        children: [city],
      },
      {
        type: "tab",
        key: "settings",
        label: "Settings",
        children: [
          group("settings.backups", "Backups", [
            own(DAYS, "Days before the end", NUMBER, {
              default: "30",
              default_text: "30",
              minimum: 7,
              maximum: 90,
              warning: WARNING,
            }),
            own(SPEED, "Upload speed", NUMBER, { default_text: "500" }),
            own(
              NIGHTLY,
              "Nightly",
              { type: "checkbox", required: false },
              { default: "true", default_text: "Yes" },
            ),
            own(PERIOD, "Period", {
              type: "select",
              required: false,
              choices: [
                { value: "daily", label: "Every day" },
                { value: "weekly", label: "Every week" },
              ],
            }),
          ]),
        ],
      },
    ],
  },
};

const GLOBAL = (value: string) => ({ value, source: null });
const FROM = (value: string) => ({
  value,
  source: { level: "client", id: "2", name: "Acme Trading" },
});
let stored: Record<string, unknown>;
let inherited: Record<string, unknown>;
let editable: boolean;
let refusal: Record<string, string[]> | null;
let writes: { method: string; body: Record<string, unknown> }[];

beforeAll(warmViews, 60_000);
beforeEach(() => {
  stored = { [DAYS]: null, [SPEED]: null, [NIGHTLY]: null, [PERIOD]: null };
  inherited = {
    [DAYS]: GLOBAL("30"),
    [SPEED]: FROM("500"),
    [NIGHTLY]: FROM("true"),
    [PERIOD]: GLOBAL("weekly"),
  };
  editable = true;
  refusal = null;
  writes = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      const url = new URL(input.toString());
      const method = options?.method ?? "GET";
      if (method !== "GET" && !url.pathname.includes("/view-preferences/")) {
        const body = JSON.parse(String(options?.body));
        writes.push({ method, body });
        if (refusal)
          return new Response(JSON.stringify(refusal), { status: 400 });
        return new Response(JSON.stringify({ id: 1, ...body }), {
          status: method === "POST" ? 201 : 200,
        });
      }
      return new Response(
        JSON.stringify(
          url.pathname.includes("/view-preferences/")
            ? { columns: ["name"] }
            : url.pathname.includes("/views/")
              ? metadata
              : /tenancy\.client\/\d+$/.test(url.pathname)
                ? {
                    id: 1,
                    name: "Client 1",
                    city: "Lahore",
                    ...stored,
                    inherited_settings: inherited,
                    actions: { edit: { allowed: editable } },
                  }
                : { count: 0, next: null, previous: null, results: [] },
        ),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

async function open(address = "/clients/1#tab=settings") {
  const router = makeRouter(createMemoryHistory({ initialEntries: [address] }));
  render(<App startData={startData} router={router} />);
  await screen.findByRole(
    "tab",
    { name: "Settings", selected: true },
    { timeout: 5000 },
  );
  return userEvent.setup();
}
async function edit() {
  const user = await open();
  await user.click(screen.getByRole("button", { name: "Edit" }));
  await screen.findByRole("textbox", { name: "Days before the end" });
  return user;
}
const panel = () => screen.getByRole("tabpanel");
const said = () => panel().textContent!.replace(/\s+/g, " ");
const box = (label: string) =>
  screen.getByRole<HTMLInputElement>("textbox", { name: label });
const type = (label: string, value: string) =>
  fireEvent.change(box(label), { target: { value } });
const save = (user: ReturnType<typeof userEvent.setup>) =>
  user.keyboard("{Control>}s{/Control}");
async function sent() {
  await waitFor(() => expect(writes).toHaveLength(1));
  return writes[0].body;
}
const settingKeys = (body: object) =>
  Object.keys(body).filter((key) => key.includes("__"));
const describedBy = (element: HTMLElement) =>
  (element.getAttribute("aria-describedby") ?? "")
    .split(" ")
    .map((id) => document.getElementById(id)?.textContent ?? "")
    .join(" ");

it("reads an inherited value in grey, with the name of its record as a link to it", async () => {
  await open();
  expect(said()).toContain(LINE);
  expect(said()).toContain("Days before the end");
  expect(said()).toContain("30");
  expect(said()).toContain("500");
  const links = within(panel()).getAllByRole("link", { name: "Acme Trading" });
  expect(links[0].getAttribute("href")).toBe("/clients/2#tab=settings");
  // only what comes from a record is named: the value from Settings has no name beside it
  expect(links).toHaveLength(2);
  expect(said()).not.toContain("Inherited:");
});

it("reads an own value with what would be inherited below it", async () => {
  stored = { ...stored, [DAYS]: "45", [SPEED]: "800" };
  await open();
  expect(said()).toContain("45");
  expect(said()).toContain("Inherited: 30");
  expect(said()).toContain("800");
  expect(said()).toContain("Inherited: 500 from Acme Trading");
});

it("says Unknown where SHISO cannot tell which server counts", async () => {
  inherited = { ...inherited, [SPEED]: { value: null, source: null } };
  await open();
  expect(said()).toContain("Unknown");
  expect(said()).toContain("SHISO cannot tell which server counts here.");
});

it("shows the values and no Edit where the record cannot be edited", async () => {
  editable = false;
  await open();
  expect(said()).toContain("500");
  expect(
    screen.getByRole("button", { name: "Edit" }).getAttribute("aria-disabled"),
  ).toBe("true");
  expect(within(panel()).queryAllByRole("textbox")).toHaveLength(0);
});

it("holds the grey value in an empty field and says Inherited below a typed one", async () => {
  await edit();
  expect(box("Days before the end").value).toBe("");
  expect(box("Days before the end").placeholder).toBe("30");
  expect(box("Upload speed").placeholder).toBe("500");
  expect(said()).not.toContain("Inherited:");
  type("Days before the end", "45");
  expect(said()).toContain("Inherited: 30");
  type("Upload speed", "800");
  expect(said()).toContain("Inherited: 500 from Acme Trading");
});

it("offers the way back as the first choice of a yes or no", async () => {
  const user = await edit();
  await user.click(screen.getByRole("button", { name: /^(?!Help:).*Nightly/ }));
  expect(
    screen.getAllByRole("option").map((option) => option.textContent),
  ).toEqual(["Yes (from Acme Trading)", "Yes", "No"]);
});

it.each([
  ["Nightly", ["Yes (from Settings)", "Yes", "No"], GLOBAL("true")],
  ["Period", ["Every week (from Settings)", "Every day", "Every week"], null],
])("offers the way back to Settings for %s", async (label, options, from) => {
  if (from) inherited = { ...inherited, [NIGHTLY]: from };
  const user = await edit();
  await user.click(
    screen.getByRole("button", { name: new RegExp(`^(?!Help:).*${label}`) }),
  );
  expect(
    screen.getAllByRole("option").map((option) => option.textContent),
  ).toEqual(options);
});

it("warns while one types outside the suggested range, and saves all the same", async () => {
  const user = await edit();
  type("Days before the end", "500");
  expect(said()).toContain(WARNING);
  await save(user);
  expect(await sent()).toEqual({ [DAYS]: "500" });
});

it("tells a screen reader the source of a grey value and the warning", async () => {
  await edit();
  expect(describedBy(box("Upload speed"))).toMatch(/inherited.*Acme Trading/i);
  type("Days before the end", "500");
  expect(describedBy(box("Days before the end"))).toContain(WARNING);
});

it("sends no setting when only the name is changed", async () => {
  stored = { ...stored, [DAYS]: "45" };
  const user = await edit();
  type("Name", "Renamed");
  type("Upload speed", "8");
  type("Upload speed", "");
  await save(user);
  expect(await sent()).toEqual({ name: "Renamed" });
});

it("sends an emptied field, so the inherited value counts again", async () => {
  stored = { ...stored, [DAYS]: "45" };
  const user = await edit();
  type("Days before the end", "");
  await save(user);
  const body = await sent();
  expect(Object.keys(body)).toEqual([DAYS]);
  expect(["", null]).toContain(body[DAYS]);
});

it("keeps a typed value that equals the inherited one", async () => {
  const user = await edit();
  type("Days before the end", "30");
  await save(user);
  expect(await sent()).toEqual({ [DAYS]: "30" });
});

it("has the tab on a new client with one line and no field, and sends no setting", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/clients/new"] }),
  );
  render(<App startData={startData} router={router} />);
  const user = userEvent.setup();
  await user.type(
    await screen.findByRole("textbox", { name: "Name" }, { timeout: 5000 }),
    "New one",
  );
  await user.click(screen.getByRole("tab", { name: "Settings" }));
  expect(said()).toContain("Save the client to give it values of its own.");
  expect(within(panel()).queryAllByRole("textbox")).toHaveLength(0);
  expect(said()).not.toContain("Upload speed");
  await save(user);
  const body = await sent();
  expect(body.name).toBe("New one");
  expect(settingKeys(body)).toEqual([]);
});

async function refusedFromAnotherTab() {
  const message = "The value must be at most 3650.";
  refusal = { [DAYS]: [message] };
  const user = await edit();
  type("Days before the end", "9999");
  await user.click(screen.getByRole("tab", { name: "People" }));
  await save(user);
  return { user, message };
}
const selected = () =>
  screen.getByRole("tab", { name: "Settings" }).getAttribute("aria-selected");

it("opens the tab Settings on a refusal of a setting and gives its field the cursor", async () => {
  const { message } = await refusedFromAnotherTab();
  await waitFor(() => expect(selected()).toBe("true"));
  await waitFor(() =>
    expect(document.activeElement).toBe(box("Days before the end")),
  );
  // once at its field; the summary above the form names the field before it
  expect(screen.getAllByText(message, { exact: true })).toHaveLength(1);
});

it("opens the tab again from the link in the summary above the form", async () => {
  const { user, message } = await refusedFromAnotherTab();
  await waitFor(() => expect(selected()).toBe("true"));
  await user.click(screen.getByRole("tab", { name: "People" }));
  expect(selected()).toBe("false");
  await user.click(
    screen.getByRole("link", { name: `Days before the end: ${message}` }),
  );
  await waitFor(() => expect(selected()).toBe("true"));
  await waitFor(() =>
    expect(document.activeElement).toBe(box("Days before the end")),
  );
});

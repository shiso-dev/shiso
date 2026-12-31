// A save writes only what the person changed: what somebody else saved meanwhile stays.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { RecordData, ViewMetadata, ViewNode } from "../../lib/view-types";

const field = (
  name: string,
  label: string,
  input: Record<string, unknown>,
  more: Record<string, unknown> = {},
) =>
  ({
    type: "field",
    key: name,
    field: name,
    label,
    input,
    ...more,
  }) as unknown as ViewNode;
const metadata: ViewMetadata = {
  hash: "only-changes",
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
      {
        type: "group",
        key: "details",
        label: "Client",
        children: [
          field("name", "Name", { type: "text" }),
          field("city", "City", { type: "text" }),
          field("limit", "Limit", { type: "number" }),
          field("starts", "Starts", { type: "datetime" }),
          field(
            "parent",
            "Parent",
            { type: "reference", endpoint: "/api/v1/models/tenancy.client/" },
            { display_field: "parent_name" },
          ),
          field("contacts", "Contacts", {
            type: "lines",
            columns: [
              { name: "name", label: "Person", input: { type: "text" } },
              { name: "role", label: "Role", input: { type: "text" } },
            ],
          }),
        ],
      },
    ],
  },
};
let rows: RecordData[];
/** The form as the server describes it; a test may add what goes along with a field. */
let served: ViewMetadata;
/** The status the next writes are answered with, in place of success. */
let failing: number | null;
let writes: { method: string; body: unknown; key: string | null }[];
let networkDown: boolean;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  rows = [1, 2, 3].map((id) => ({
    id,
    name: `Client ${id}`,
    city: "Lahore",
    limit: 5,
    starts: "2026-12-24T17:00:05.250123Z",
    parent: 2,
    parent_name: "Client 2",
    contacts: [{ id: 7, name: "Sana", role: "" }],
    actions: { edit: { allowed: true } },
  }));
  writes = [];
  networkDown = false;
  served = metadata;
  failing = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      const url = new URL(input.toString());
      const method = options?.method ?? "GET";
      const one = rows.find(
        (row) => String(row.id) === url.pathname.split("/").at(-1),
      );
      if (method !== "GET" && !url.pathname.includes("/view-preferences/")) {
        const body = JSON.parse(String(options?.body));
        writes.push({
          method,
          body,
          key: new Headers(options?.headers).get("Idempotency-Key"),
        });
        if (networkDown) throw new TypeError("Failed to fetch");
        if (failing) return new Response("Gateway", { status: failing });
        return new Response(JSON.stringify({ ...rows[0], ...body }), {
          status: method === "POST" ? 201 : 200,
        });
      }
      return new Response(
        JSON.stringify(
          url.pathname.includes("/view-preferences/")
            ? { columns: ["name"] }
            : url.pathname.includes("/views/")
              ? served
              : /tenancy\.client\/\d+$/.test(url.pathname)
                ? one
                : {
                    count: rows.length,
                    next: null,
                    previous: null,
                    results: rows,
                  },
        ),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

async function edit() {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/clients/1"] }),
  );
  render(<App startData={startData} router={router} />);
  const user = userEvent.setup();
  await user.click(
    await screen.findByRole("button", { name: "Edit" }, { timeout: 5000 }),
  );
  await screen.findByRole("textbox", { name: "Name" });
  await screen.findByRole("combobox", { name: "Parent" });
  await screen.findByRole("textbox", { name: "Row 1 Role" });
  return user;
}
const type = (label: string, value: string) =>
  fireEvent.change(
    screen.getByLabelText(label, { selector: "input, textarea" }),
    {
      target: { value },
    },
  );
const save = (user: ReturnType<typeof userEvent.setup>) =>
  user.keyboard("{Control>}s{/Control}");
async function pick(user: ReturnType<typeof userEvent.setup>, name: string) {
  const parent = screen.getByRole("combobox", { name: "Parent" });
  await user.clear(parent);
  await user.type(parent, name);
  await user.click(await screen.findByRole("option", { name }));
}
async function sent() {
  await waitFor(() => expect(writes).toHaveLength(1));
  return writes[0].body;
}

it("sends only the field the person changed", async () => {
  const user = await edit();
  type("Name", "Renamed");
  await save(user);
  expect(await sent()).toEqual({ name: "Renamed" });
});

it("does not send a field that was changed and changed back", async () => {
  const user = await edit();
  const starts = (
    screen.getByLabelText("Starts", { selector: "input" }) as HTMLInputElement
  ).value;
  type("Limit", "6");
  type("Limit", "5");
  type("Starts", "2027-01-01T10:00");
  type("Starts", starts);
  type("Row 1 Role", "Finance");
  type("Row 1 Role", "");
  await pick(user, "Client 3");
  await pick(user, "Client 2");
  type("City", "Karachi");
  await save(user);
  expect(await sent()).toEqual({ city: "Karachi" });
});

it("sends a changed number, moment, reference and the whole changed line list", async () => {
  const user = await edit();
  type("Limit", "6");
  type("Starts", "2027-01-01T10:00");
  type("Row 1 Role", "Finance");
  await pick(user, "Client 3");
  await save(user);
  expect(await sent()).toEqual({
    limit: 6,
    starts: new Date("2027-01-01T10:00").toISOString(),
    contacts: [{ id: 7, name: "Sana", role: "Finance" }],
    parent: "3",
  });
});

it("sends an empty change when Save is pressed on an unchanged record", async () => {
  const user = await edit();
  await save(user);
  expect(await sent()).toEqual({});
});

it("still sends everything for a new record", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/clients/new"] }),
  );
  render(<App startData={startData} router={router} />);
  const user = userEvent.setup();
  await user.type(
    await screen.findByRole("textbox", { name: "Name" }, { timeout: 5000 }),
    "New one",
  );
  await save(user);
  expect(Object.keys((await sent()) as object).sort()).toEqual(
    ["city", "contacts", "limit", "name", "parent", "starts"].sort(),
  );
});

it("repeats the same request after an answer that never came, and still sends what was taken back", async () => {
  const user = await edit();
  networkDown = true;
  type("Name", "Renamed");
  await save(user);
  await waitFor(() => expect(writes).toHaveLength(1));
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveProperty(
      "disabled",
      false,
    ),
  );
  await save(user);
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1].body).toEqual(writes[0].body);
  expect(writes[1].key).toBe(writes[0].key);
  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveProperty(
      "disabled",
      false,
    ),
  );
  // the server may hold "Renamed": the old name has to reach it
  networkDown = false;
  type("Name", "Client 1");
  await save(user);
  await waitFor(() => expect(writes).toHaveLength(3));
  expect(writes[2].body).toEqual({ name: "Client 1" });
});

/** The form with `judged_with` on the named inputs. */
function goingWith(pairs: Record<string, string[]>) {
  const add = (node: ViewNode): ViewNode => ({
    ...node,
    ...(node.input && pairs[node.field!]
      ? { input: { ...node.input, judged_with: pairs[node.field!] } }
      : {}),
    ...(node.children ? { children: node.children.map(add) } : {}),
  });
  served = {
    ...metadata,
    hash: JSON.stringify(pairs),
    form: add(metadata.form),
  };
}

it("sends what a changed field is judged with, as the form shows it", async () => {
  goingWith({ name: ["city", "starts", "not_in_form"] });
  const user = await edit();
  type("Name", "Renamed");
  await save(user);
  expect(await sent()).toEqual({
    name: "Renamed",
    city: "Lahore",
    starts: new Date("2026-12-24T17:00:05.250Z").toISOString(),
  });
});

it("sends nothing along for a field that was not changed", async () => {
  goingWith({ name: ["city"] });
  const user = await edit();
  type("Limit", "6");
  await save(user);
  expect(await sent()).toEqual({ limit: 6 });
});

it("keeps a save the server failed to answer as one that may have been written", async () => {
  goingWith({ name: ["city"], city: ["limit"] });
  const user = await edit();
  const ready = () =>
    waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Name" })).toHaveProperty(
        "disabled",
        false,
      ),
    );
  failing = 504;
  type("Name", "Renamed");
  await save(user);
  // the error dialog
  const dismiss = async () => {
    await user.click(
      (await screen.findAllByRole("button", { name: "Close" })).at(-1)!,
    );
    await ready();
  };
  await dismiss();
  expect(writes).toHaveLength(1);
  await save(user);
  await waitFor(() => expect(writes).toHaveLength(2));
  // the same request, so the server answers it once
  expect(writes[1]).toEqual(writes[0]);
  await dismiss();
  failing = null;
  type("Name", "Client 1");
  await save(user);
  await waitFor(() => expect(writes).toHaveLength(3));
  expect(writes[2].body).toEqual({ name: "Client 1", city: "Lahore" });
});

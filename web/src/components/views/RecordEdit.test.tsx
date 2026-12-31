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
import axe from "axe-core";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { RecordData, ViewMetadata } from "../../lib/view-types";

const metadata: ViewMetadata = {
  hash: "forms",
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
          {
            type: "button",
            key: "delete",
            action: "delete",
            label: "Delete",
            kind: "menu",
            destructive: true,
            confirm: "This permanently deletes the client.",
          },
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
            input: { type: "text", required: true, max_length: 200 },
          },
          {
            type: "field",
            key: "slug",
            field: "slug",
            label: "Short name",
            input: { type: "text", required: true },
          },
          {
            type: "field",
            key: "parent",
            field: "parent",
            label: "Parent",
            input: {
              type: "reference",
              required: false,
              endpoint: "/api/v1/models/tenancy.client/",
            },
          },
        ],
      },
    ],
  },
};
let rows: RecordData[];
let writeError: unknown;
let writes: { method: string; body: unknown }[];
beforeAll(warmViews, 60_000);
beforeEach(() => {
  rows = [1, 2].map((id) => ({
    id,
    name: `Client ${id}`,
    slug: `client-${id}`,
    parent: null,
    actions: { edit: { allowed: true }, delete: { allowed: true } },
  }));
  writeError = undefined;
  writes = [];
  vi.stubGlobal(
    "confirm",
    vi.fn(() => false),
  );
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      const url = new URL(input.toString());
      if (url.pathname.includes("/view-preferences/"))
        return new Response(
          JSON.stringify({
            columns: metadata.list.children!.map((col) => col.key),
          }),
        );
      const method = options?.method ?? "GET";
      if (method !== "GET") {
        const body = options?.body
          ? JSON.parse(String(options.body))
          : undefined;
        writes.push({ method, body });
        if (writeError !== undefined)
          return new Response(JSON.stringify(writeError), {
            status: method === "DELETE" ? 409 : 400,
          });
        if (method === "DELETE") {
          rows = rows.filter(
            (row) => String(row.id) !== url.pathname.split("/").at(-1),
          );
          return new Response(null, { status: 204 });
        }
        const index =
          method === "POST"
            ? rows.length
            : rows.findIndex(
                (row) => String(row.id) === url.pathname.split("/").at(-1),
              );
        rows[index] = {
          ...rows[index],
          ...body,
          id: rows[index]?.id ?? index + 1,
          actions: { edit: { allowed: true }, delete: { allowed: true } },
        };
        return new Response(JSON.stringify(rows[index]), {
          status: method === "POST" ? 201 : 200,
        });
      }
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata
            : /tenancy\.client\/\d+$/.test(url.pathname)
              ? rows.find(
                  (row) => String(row.id) === url.pathname.split("/").at(-1),
                )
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
function mount(path = "/clients") {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  const result = render(<App startData={startData} router={router} />);
  return { ...result, router, user: userEvent.setup() };
}
it("turns the declared form editable in place, fields where they were", async () => {
  const { user, container } = mount("/clients/1");
  await screen.findByRole("heading", { name: "Client 1", level: 1 });
  const labels = () =>
    Array.from(container.querySelectorAll("dt")).map((dt) =>
      dt.textContent?.replace(/\s*\*$/, ""),
    );
  const before = labels();
  // the empty field has its label while reading too
  expect(before).toEqual(["Short name", "Parent"]);
  expect(screen.queryByRole("textbox")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Edit" }));
  const slug = await screen.findByRole("textbox", {
    name: "Short name",
  });
  expect(labels()).toEqual(before);
  expect(slug.closest("dd")?.previousElementSibling?.textContent).toContain(
    "Short name",
  );
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  expect((await axe.run(container)).violations).toEqual([]);
});
it("turns Edit into Save and Discard in its place, Save off until something is changed", async () => {
  const { user } = mount("/clients/1");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await screen.findByRole("textbox", { name: "Name" });
  const buttons = document.getElementById("record-buttons")!;
  const save = () =>
    within(buttons).getByRole("button", { name: "Save changes" });
  const discard = () =>
    within(buttons).getByRole("button", { name: "Discard changes" });
  expect(save().textContent).toBe("Save");
  expect(save().getAttribute("data-kind")).toBe("primary");
  expect(discard().textContent).toBe("Discard");
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  // off while nothing is changed, yet reachable, and pressing it writes nothing
  expect(save().getAttribute("aria-disabled")).toBe("true");
  expect(discard().getAttribute("aria-disabled")).not.toBe("true");
  await user.click(save());
  expect(writes).toEqual([]);
  // Owner, 11 November: an unchanged edit still has a way back to reading.
  await user.click(discard());
  await screen.findByRole("heading", { name: "Client 1", level: 1 });
  expect(screen.queryByRole("textbox")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Edit" }));
  const name = await screen.findByRole("textbox", { name: "Name" });
  await user.type(name, " edited");
  expect(save().getAttribute("aria-disabled")).not.toBe("true");
  expect(save().getAttribute("aria-keyshortcuts")).toMatch(
    /^(Control|Meta)[+]S$/,
  );
  await user.clear(name);
  await user.type(name, "Client 1");
  expect(save().getAttribute("aria-disabled")).toBe("true");
  await user.type(name, " edited");
  await user.click(discard());
  await screen.findByRole("heading", { name: "Client 1", level: 1 });
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(writes).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Edit" }));
  expect(
    (
      (await screen.findByRole("textbox", {
        name: "Name",
      })) as HTMLInputElement
    ).value,
  ).toBe("Client 1");
});
it("keeps New on a new record, which saves what was typed and opens an empty one", async () => {
  const { user, router } = mount("/clients/new");
  const name = await screen.findByRole("textbox", { name: "Name" });
  const create = () => screen.getByRole("button", { name: "New" });
  // nothing typed: it is already an empty new record
  await user.click(create());
  expect(writes).toEqual([]);
  await user.type(name, "New client");
  await user.type(
    screen.getByRole("textbox", { name: "Short name" }),
    "new-client",
  );
  await user.click(create());
  await waitFor(() => expect(writes).toHaveLength(1));
  await waitFor(() =>
    expect(
      screen.getByRole<HTMLInputElement>("textbox", { name: "Name" }).value,
    ).toBe(""),
  );
  expect(router.state.location.pathname).toBe("/clients/new");
  expect(writes).toHaveLength(1);
});
it("opens a new record as the same form, empty and editable, with serializer errors inline", async () => {
  const { user, container, router } = mount();
  await user.click(
    await screen.findByRole("button", { name: "New" }, { timeout: 5000 }),
  );
  expect(router.state.location.pathname).toBe("/clients/new");
  const name = await screen.findByRole("textbox", { name: "Name" });
  expect((name as HTMLInputElement).value).toBe("");
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  // A new record starts editable, so Save and Discard show before any typing.
  expect(screen.getByRole("button", { name: "Save changes" })).toBeTruthy();
  await user.type(name, "New client");
  await user.type(
    screen.getByRole("textbox", { name: "Short name" }),
    "new-client",
  );
  writeError = {
    name: ["A client already uses this name."],
    non_field_errors: ["Review both fields."],
    unexpected: [{ nested: "Keep this message." }],
  };
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Keep this message.");
  expect(alert.textContent).toContain("Review both fields.");
  await waitFor(() => expect(document.activeElement).toBe(name));
  expect(name.getAttribute("aria-invalid")).toBe("true");
  expect(
    document.getElementById(name.getAttribute("aria-describedby")!)
      ?.textContent,
  ).toContain("already uses");
  expect((await axe.run(container)).violations).toEqual([]);
  writeError = undefined;
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByRole("heading", { name: "New client", level: 1 });
  expect(router.state.location.pathname).toBe("/clients/3");
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(writes.at(-1)).toEqual({
    method: "POST",
    body: { name: "New client", slug: "new-client", parent: null },
  });
});
it("discards a new record back to where it came from", async () => {
  const { user, router } = mount();
  await user.click(
    await screen.findByRole("button", { name: "New" }, { timeout: 5000 }),
  );
  await user.type(
    await screen.findByRole("textbox", { name: "Name" }),
    "Half done",
  );
  await user.click(screen.getByRole("button", { name: "Discard changes" }));
  await waitFor(() => expect(router.state.location.pathname).toBe("/clients"));
  expect(writes).toEqual([]);
});
it("saves a changed record before following a breadcrumb", async () => {
  const { user, router } = mount();
  await user.click(
    await screen.findByRole("link", { name: "Client 1" }, { timeout: 5000 }),
  );
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const name = await screen.findByRole("textbox", { name: "Name" });
  await user.clear(name);
  await user.type(name, "Renamed client");
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  await user.click(within(crumbs).getByRole("link", { name: "Clients" }));
  await waitFor(() => expect(router.state.location.pathname).toBe("/clients"));
  expect(writes).toEqual([
    { method: "PATCH", body: { name: "Renamed client" } },
  ]);
  expect(
    await screen.findByRole("link", { name: "Renamed client" }),
  ).toBeTruthy();
  expect(window.confirm).not.toHaveBeenCalled();
});
it("stays on the record, with its messages and a toast, when auto save is refused", async () => {
  const { user, router } = mount("/clients/1");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const name = await screen.findByRole("textbox", { name: "Name" });
  await user.type(name, " edited");
  writeError = { name: ["A client already uses this name."] };
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  await user.click(within(crumbs).getByRole("link", { name: "Clients" }));
  await waitFor(() => expect(writes).toHaveLength(1));
  await screen.findAllByText(/already uses this name/);
  expect(router.state.location.pathname).toBe("/clients/1");
  await waitFor(async () =>
    expect(
      (await screen.findAllByRole("alert")).some((alert) =>
        alert.textContent?.includes("Review the highlighted fields"),
      ),
    ).toBe(true),
  );
  expect(screen.getByRole("button", { name: "Save changes" })).toBeTruthy();
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  expect(event.defaultPrevented).toBe(true);
});
it("leaves Escape to an open picker, then discards", async () => {
  const { user } = mount("/clients/1");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const parent = await screen.findByRole("combobox", { name: "Parent" });
  await user.type(parent, "Cl");
  await screen.findByRole("listbox", {}, { timeout: 5000 });
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull());
  expect(screen.getByRole("combobox", { name: "Parent" })).toBeTruthy();
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(screen.queryByRole("combobox", { name: "Parent" })).toBeNull(),
  );
  await screen.findByRole("heading", { name: "Client 1", level: 1 });
  expect(writes).toEqual([]);
});
it("saves with Ctrl+S, shows Changes saved and returns to reading", async () => {
  const { user } = mount("/clients/1");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const name = await screen.findByRole("textbox", { name: "Name" });
  fireEvent.change(name, { target: { value: "Changed client" } });
  await user.keyboard("{Control>}s{/Control}");
  await screen.findByRole("heading", { name: "Changed client", level: 1 });
  await screen.findByText("Changes saved.");
  expect(writes[0]?.method).toBe("PATCH");
  expect(screen.queryByRole("textbox")).toBeNull();
});
it("Ctrl+S inside a record field first settles what was typed", async () => {
  const { user } = mount("/clients/1");
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const parent = await screen.findByRole("combobox", { name: "Parent" });
  await user.clear(parent);
  await user.type(parent, "Client 2");
  await user.keyboard("{Control>}s{/Control}");
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]?.body).toMatchObject({ parent: "2" });
});
it("deletes from the gear menu and shows a referenced-record conflict", async () => {
  const { user } = mount("/clients/1");
  await screen.findByRole("heading", { name: "Client 1", level: 1 });
  const opener = screen.getByRole("button", { name: "Record actions" });
  await user.click(opener);
  await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
  const dialog = await screen.findByRole("dialog", {
    name: "Delete Client 1?",
  });
  expect(dialog.contains(document.activeElement)).toBe(true);
  writeError = { detail: "This client still has projects. Delete them first." };
  await user.click(within(dialog).getByRole("button", { name: "Delete" }));
  // The refusal is the plain error dialog; the confirmation stays under it.
  const refusal = await screen.findByRole("dialog", {
    name: "Could not do that",
  });
  expect(refusal.textContent).toContain("still has projects");
  expect(within(dialog).queryByRole("alert")).toBeNull();
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(
      screen.queryByRole("dialog", { name: "Could not do that" }),
    ).toBeNull(),
  );
  await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(document.activeElement).toBe(opener));
  writeError = undefined;
  await user.click(opener);
  await user.click(await screen.findByRole("menuitem", { name: "Delete" }));
  await user.click(
    within(await screen.findByRole("dialog")).getByRole("button", {
      name: "Delete",
    }),
  );
  await screen.findByRole("heading", { name: "Clients", level: 1 });
  expect(screen.queryByRole("link", { name: "Client 1" })).toBeNull();
});

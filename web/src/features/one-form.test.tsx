/** One form for reading, editing and New: a declared field or block stands in its place in all
 * three, empty or not (decisions 0122, 0223). */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createServices, ServicesContext } from "../lib/services";
import { startData } from "../test-data";
import type { RecordForm } from "../lib/use-record-form";
import type { ViewAction, ViewNode } from "../lib/view-types";
import "./mail/register";
import { askedLine } from "../components/views/Fields";
import { FieldInput } from "../components/views/FieldInput";
import { FormView } from "../components/views/FormView";

const navigate = vi.hoisted(() => vi.fn());
const run = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<object>()),
  useNavigate: () => navigate,
  useRouter: () => ({}),
  Link: ({ children }: { children: React.ReactNode }) => <a>{children}</a>,
}));
vi.mock("../lib/use-page-location", () => ({
  usePageLocation: () => ({
    pathname: "/clients/new",
    hash: "",
    searchStr: "",
    state: {},
  }),
}));

const fetched = vi.fn(async () => new Response("{}", { status: 404 }));
beforeEach(() => {
  navigate.mockClear();
  run.mockClear();
  fetched.mockClear();
  vi.stubGlobal("fetch", fetched);
});
afterEach(() => vi.unstubAllGlobals());

const field = (name: string, label: string, more: object = {}) => ({
  type: "field",
  key: name,
  field: name,
  label,
  ...more,
});
const text = { input: { type: "text" } };
const form = (...children: object[]) =>
  ({
    type: "form",
    key: "form",
    label: "Client",
    title: "name",
    children,
  }) as unknown as ViewNode;
const group = (...children: object[]) => ({
  type: "group",
  key: "details",
  label: "Details",
  children,
});
const tab = (key: string, label: string, child: object) => ({
  type: "tab",
  key,
  label,
  children: [child],
});

const writing = (values: Record<string, unknown>, save = vi.fn()) =>
  ({
    values,
    nodes: [],
    prefix: "f",
    errors: { fields: {}, alert: [] },
    rawErrors: {},
    pending: false,
    set: () => undefined,
    save,
  }) as unknown as RecordForm;

function draw(
  node: ViewNode,
  record: Record<string, unknown>,
  state?: RecordForm,
  actions: ViewAction[] = [],
) {
  const services = createServices(startData);
  const creating = record.id === "new";
  return render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={new QueryClient()}>
        <FormView
          node={node}
          record={record as never}
          declaredActions={actions}
          run={run}
          form={state}
          creating={creating}
          model="tenancy.Client"
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
}
const labels = () =>
  [...document.querySelectorAll("dt")].map((dt) => dt.textContent);

const facts = form(
  group(
    field("city", "City", text),
    field("seen", "Last checked", { widget: "time" }),
    field("secret", "Password", { input: { type: "password" } }),
    field("hidden", "Not sent to this person"),
    field("end", "Recovered", { visible: [["end", "!=", null]] }),
  ),
);

// the labels a person sees: a row that only keeps its room for Edit has none
const shown = () =>
  [...document.querySelectorAll("dt:not([data-unseen])")].map(
    (dt) => dt.textContent,
  );

it("has no label without a value for what nobody can fill in there", () => {
  const saved = { id: 1, name: "Acme", city: null, seen: null, end: null };
  draw(facts, saved);
  expect(shown()).toEqual(["City"]);
  // what is never sent back keeps the room of its row, so nothing moves on Edit
  expect(labels()).toEqual(["City", "Password"]);
  cleanup();
  draw(facts, saved, writing({ city: "", secret: "" }));
  expect(shown()).toEqual(["City", "Password"]);
  cleanup();
  draw(facts, { id: "new" }, writing({ city: "", secret: "" }));
  expect(shown()).toEqual(["City", "Password"]);
});

it("has no heading over details that are not there", () => {
  const node = form(
    group(field("result", "Result", { widget: "detail_rows", block: true })),
  );
  draw(node, { id: 1, name: "Acme", result: null });
  expect(screen.queryByText("Result")).toBeNull();
});

it("shows no and nought, which are values", () => {
  const node = form(
    group(field("open", "Open"), field("count", "Count", { widget: "number" })),
  );
  draw(node, { id: 1, name: "Acme", open: false, count: 0 });
  expect(shown()).toEqual(["Open", "Count"]);
});

it("draws an empty choice as nothing, never as an empty badge", () => {
  draw(form(group(field("state", "State", { widget: "status" }))), {
    id: 1,
    name: "Acme",
    state: "",
  });
  expect(labels()).toEqual([]);
});

const people = form(
  group(field("city", "City", text)),
  tab(
    "people",
    "People",
    field("contacts", "People", {
      widget: "line_table",
      block: true,
      columns: [{ name: "name", label: "Name" }],
    }),
  ),
);

it("has on New no table that nobody fills in", () => {
  draw(people, { id: 1, name: "Acme", city: "", contacts: null });
  expect(screen.getByText("No people yet.")).toBeTruthy();
  cleanup();
  draw(people, { id: "new" });
  expect(screen.queryByText("No people yet.")).toBeNull();
});

const related = form(
  group(field("city", "City", text)),
  tab(
    "repositories",
    "Repositories",
    field("id", "Repositories", {
      widget: "related_records",
      route: "/repositories",
      target_filter: "project",
      related: {
        endpoint: "/api/v1/models/source.repository/",
        label: "Repositories",
        card: { title: "address", looks: {} },
        create: true,
      },
    }),
  ),
);

it("has no tab on New for what only a saved record collects, and no tab bar", () => {
  draw(related, { id: "new" });
  expect(screen.queryByRole("tablist")).toBeNull();
  expect(screen.queryByText("No repositories yet.")).toBeNull();
  expect(fetched).not.toHaveBeenCalled();
});

it("shows the messages card on New, its buttons off, without a request", async () => {
  draw(
    form(group(field("city", "City", text)), {
      type: "chatter",
      key: "chatter",
      label: "",
    }),
    { id: "new" },
  );
  const card = await screen.findByRole("region", { name: "Record history" });
  for (const name of ["Send message", "Log note"])
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name }).disabled,
    ).toBe(true);
  expect(card.textContent).toContain(
    "Messages start when the record is saved.",
  );
  expect(fetched).not.toHaveBeenCalled();
});

it("keeps on New a value the server starts with, and drops an empty group", () => {
  draw(
    form(
      group(field("state", "State", { start: "Not invited" })),
      tab("summary", "Summary", field("seen", "Last checked")),
    ),
    { id: "new" },
    writing({}),
  );
  expect(labels()).toEqual(["State"]);
  expect(screen.queryByRole("tablist")).toBeNull();
});

it("draws a choice that reads as a badge as that badge while editing", () => {
  const node = field("severity", "Severity", {
    widget: "status",
    looks: { warning: { label: "Warning", tone: "warning", icon: "warning" } },
    input: {
      type: "select",
      choices: [{ value: "warning", label: "Warning" }],
    },
  }) as unknown as ViewNode;
  render(<FieldInput node={node} form={writing({ severity: "warning" })} />);
  expect(
    screen
      .getByRole("button", { name: /Warning/ })
      .querySelector('[data-tone="warning"]'),
  ).toBeTruthy();
});

it("draws a plain choice in its field as its word", () => {
  const node = field("security", "Security", {
    widget: "text",
    input: {
      type: "select",
      choices: [{ value: "starttls", label: "STARTTLS" }],
    },
  }) as unknown as ViewNode;
  render(<FieldInput node={node} form={writing({ security: "starttls" })} />);
  expect(screen.getByRole("button", { name: /STARTTLS/ }).textContent).toBe(
    "STARTTLS",
  );
});

const smart = form(group(field("city", "City", text)), {
  type: "smartbutton",
  key: "projects",
  label: "Projects",
  action: "p",
});
const opened = {
  key: "p",
  route: "/projects",
  endpoint: "/api/v1/models/tenancy.project/",
  parameters: { client: "$id" },
} as unknown as ViewAction;

it("has the smart button on New, and pressing it saves first, as Odoo does", async () => {
  const save = vi.fn(async () => ({ id: 9, name: "Acme" }));
  draw(smart, { id: "new" }, writing({ city: "" }, save), [opened]);
  const figure = screen.getByRole("button", { name: "0 Projects" });
  expect(figure.tabIndex).toBe(-1); // the Tab key passes it
  await userEvent.click(figure);
  await waitFor(() =>
    expect(run).toHaveBeenCalledWith("p", { id: 9, name: "Acme" }, "Projects"),
  );
  expect(save).toHaveBeenCalledTimes(1);
  expect(fetched).not.toHaveBeenCalled();
});

it("a smart button on New stays where it is when the save is refused", async () => {
  const save = vi.fn(async () => null);
  draw(smart, { id: "new" }, writing({ city: "" }, save), [opened]);
  const figure = screen.getByRole("button", { name: "0 Projects" });
  expect(figure.tabIndex).toBe(-1); // the Tab key passes it
  await userEvent.click(figure);
  await waitFor(() => expect(save).toHaveBeenCalled());
  expect(run).not.toHaveBeenCalled();
});

it("draws no header button of the record while it is edited or new", () => {
  const node = form(
    {
      type: "header",
      key: "header",
      children: [
        { type: "button", key: "edit", action: "edit", label: "Edit client" },
        {
          type: "button",
          key: "new_project",
          action: "client.new_project",
          label: "New project",
          open_action: true,
        },
      ],
    },
    group(field("city", "City", text)),
  );
  const saved = { id: 1, name: "Acme", city: "", actions: {} };
  draw(node, saved, writing({ city: "" }));
  expect(screen.queryByRole("button", { name: "New project" })).toBeNull();
  cleanup();
  draw(node, { id: "new" }, writing({ city: "" }));
  expect(document.querySelector("article button")).toBeNull();
});

const columns = [
  { name: "name", label: "Name", input: { type: "text" } },
  { name: "phone", label: "Phone", input: { type: "text" } },
];
const lines = (more: object) =>
  form(
    group(field("city", "City", text)),
    tab(
      "people",
      "People",
      field("contacts", "People", {
        widget: "line_table",
        block: true,
        singular: "person",
        columns,
        ...more,
      }),
    ),
  );
const writable = { input: { type: "lines", columns } };
const oneLine = {
  id: 1,
  name: "Acme",
  city: "",
  contacts: [{ name: "Ada", phone: "" }],
};
const heads = () =>
  [...document.querySelectorAll("th")].map((th) => th.textContent);

const mayEdit = { actions: { edit: { allowed: true } } };

it("keeps every column of a writable table of lines while reading it", () => {
  draw(lines(writable), { ...oneLine, ...mayEdit });
  // the room of the remove column too, so no column changes its width on Edit
  expect(heads()).toEqual(["Name", "Phone", "Row actions"]);
  cleanup();
  // a table nobody edits still leaves out what is empty in every line
  draw(lines({}), oneLine);
  expect(heads()).toEqual(["Name"]);
});

it("has No people yet. and Add person in one empty line, read or edited", async () => {
  await import("../components/views/LineTable");
  const empty = { id: 1, name: "Acme", city: "", contacts: [], ...mayEdit };
  for (const state of [undefined, writing({ contacts: [] })]) {
    draw(lines(writable), empty, state);
    const add = await screen.findByRole("button", { name: "Add person" });
    expect(add.closest("tr")?.textContent).toContain("No people yet.");
    cleanup();
  }
});

it("shows neither Add person nor its room to who may not edit", () => {
  draw(lines(writable), {
    ...oneLine,
    actions: { edit: { allowed: false, reason: "No." } },
  });
  expect(screen.queryByRole("button", { name: "Add person" })).toBeNull();
  expect(heads()).toEqual(["Name"]);
});

it("starts Edit with a new line when Add person is pressed while reading", async () => {
  await import("../components/views/LineTable");
  draw(lines(writable), { ...oneLine, ...mayEdit });
  await userEvent.click(screen.getByRole("button", { name: "Add person" }));
  expect(run).toHaveBeenCalledWith("edit", undefined, "contacts");
  cleanup();
  askedLine.field = "contacts"; // as the page does when Edit starts
  const edited = () =>
    draw(
      lines(writable),
      { ...oneLine, ...mayEdit },
      writing({ contacts: oneLine.contacts }),
    );
  edited();
  const first = await screen.findByRole("textbox", { name: "Row 2 Name" });
  await waitFor(() => expect(document.activeElement).toBe(first));
  cleanup();
  // asked once: the next Edit has only what is saved
  edited();
  await screen.findByRole("textbox", { name: "Row 1 Name" });
  expect(screen.queryByRole("textbox", { name: "Row 2 Name" })).toBeNull();
});

it("draws an unknown yes or no of a new record as an empty box", () => {
  const node = field("has_password", "Password stored", { start: "False" });
  draw(form(group(node)), { id: "new" });
  expect(screen.getByRole<HTMLInputElement>("checkbox").checked).toBe(false);
});

it("names the kind of record above every name", () => {
  draw(form(group(field("city", "City", text))), {
    id: 1,
    name: "Phone Client",
    city: "",
  });
  expect(document.querySelector("[data-record-kind]")?.textContent).toBe(
    "Client",
  );
});

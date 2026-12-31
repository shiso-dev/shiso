import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import axe from "axe-core";
import { createServices, ServicesContext } from "../../lib/services";
import { startData } from "../../test-data";
import { columnsQuery } from "../../lib/view-data";
import { ListToolbar } from "./ListToolbar";
import { ColumnOptions } from "./ColumnOptions";
import { Toasts } from "../Toasts";
import { ErrorDialogHost } from "../ErrorDialog";
import { closeErrorDialog } from "../../lib/error-dialog";

const model = "tenancy.Environment";
const defaults = ["name", "kind", "project"];
const requests: { url: string; options?: RequestInit }[] = [];
let columns: string[];
let saved: Record<string, unknown>[];
let failWrite: boolean;
const apply = vi.fn();
beforeEach(() => {
  requests.length = 0;
  columns = [...defaults];
  saved = [];
  failWrite = false;
  closeErrorDialog();
  apply.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL | string, options?: RequestInit) => {
      const url = String(input);
      requests.push({ url, options });
      const write = options?.method && options.method !== "GET";
      if (write && failWrite)
        return new Response(
          JSON.stringify({ detail: "You cannot change this filter." }),
          { status: 403 },
        );
      const data = options?.body ? JSON.parse(String(options.body)) : {};
      if (url.includes("view-preferences")) {
        if (options?.method === "PATCH") columns = data.columns;
        if (options?.method === "DELETE") columns = [...defaults];
        return new Response(JSON.stringify({ columns }));
      }
      if (options?.method === "POST") {
        const value = {
          id: 10 + saved.length,
          ...data,
          can_edit: true,
          notice: "",
        };
        saved.push(value);
        return new Response(JSON.stringify(value), { status: 201 });
      }
      if (options?.method === "PATCH") {
        saved[0] = { ...saved[0], ...data };
        return new Response(JSON.stringify(saved[0]));
      }
      if (options?.method === "DELETE") {
        saved = [];
        return new Response(null, { status: 204 });
      }
      return new Response(
        JSON.stringify({
          count: saved.length,
          results: saved,
          next: null,
          previous: null,
        }),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());
function Harness({ shared }: { shared: boolean }) {
  const selection = useQuery(columnsQuery(model));
  return (
    <>
      <ListToolbar
        model={model}
        label="Environments"
        node={{
          type: "list",
          key: "environments.list",
          label: "Environments",
          shared_filters: shared,
          children: defaults.map((key, index) => ({
            type: "field",
            key,
            field: key,
            label: ["Environment", "Type", "Project"][index],
          })),
        }}
        groups={[{ key: "kind", label: "Type" }]}
        filters={[]}
        params={
          new URLSearchParams(
            "filter=staging&search=ERP&ordering=name&group_by=kind",
          )
        }
        start={0}
        change={vi.fn()}
        step={vi.fn()}
        applySaved={apply}
      />
      <ColumnOptions
        model={model}
        columns={defaults.map((key, index) => ({
          type: "field",
          key,
          field: key,
          label: ["Environment", "Type", "Project"][index],
        }))}
        selected={selection.data?.columns ?? defaults}
      />
      <Toasts />
    </>
  );
}
function mount(shared = true) {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Harness shared={shared} />
        <ErrorDialogHost />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return userEvent.setup();
}
it("saves personal and shared URL choices, renames and deletes with keyboard and axe", async () => {
  const user = mount();
  const trigger = screen.getByRole("button", {
    name: "Search options",
  });
  trigger.focus();
  await user.keyboard("{Enter}");
  await user.click(
    await screen.findByRole("button", { name: "Save current search" }),
  );
  await screen.findByLabelText("Favourite name");
  expect((await axe.run(document.body)).violations).toEqual([]);
  await user.type(screen.getByLabelText("Favourite name"), "My staging work");
  const save = screen.getByRole("button", { name: "Save" });
  save.focus();
  await user.keyboard("{Enter}");
  await screen.findByRole("button", { name: "My staging work" });
  const write = requests.find((request) => request.options?.method === "POST")!;
  expect(JSON.parse(String(write.options?.body))).toEqual({
    name: "My staging work",
    model,
    shared: false,
    presets: ["staging"],
    search: "ERP",
    search_field: "",
    domain: [],
    ordering: "name",
    group_by: "kind",
  });
  expect(new Headers(write.options?.headers).get("X-CSRFToken")).toBe(
    startData.csrf_token,
  );
  await user.click(
    screen.getByRole("button", { name: "Rename My staging work" }),
  );
  const name = screen.getByLabelText("New favourite name");
  await user.clear(name);
  await user.type(name, "Renamed work");
  await user.click(screen.getByRole("button", { name: "Rename" }));
  await screen.findByRole("button", { name: "Renamed work" });
  await user.click(screen.getByRole("button", { name: "Delete Renamed work" }));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Renamed work" })).toBeNull(),
  );
  // Gone at once; the request is sent when the undo toast ends (closing it ends it).
  expect(saved.some((item) => item.name === "Renamed work")).toBe(true);
  fireEvent.click(
    screen.getByRole("button", {
      name: "Dismiss: Favourite Renamed work removed.",
    }),
  );
  await waitFor(() =>
    expect(saved.some((item) => item.name === "Renamed work")).toBe(false),
  );
  await user.click(screen.getByRole("button", { name: "Save current search" }));
  await user.type(screen.getByLabelText("Favourite name"), "Everyone's work");
  await user.click(screen.getByLabelText("Share with everyone"));
  await user.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByRole("button", { name: "Everyone's work" });
  expect(saved[0].shared).toBe(true);
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(document.activeElement).toBe(
      screen.getByLabelText("Search this list"),
    ),
  );
});
it("applies viewer-trimmed choices with a notice and withholds shared writes", async () => {
  saved = [
    {
      id: 1,
      name: "Shared work",
      shared: true,
      can_edit: false,
      presets: ["staging"],
      search: "ERP",
      ordering: "name",
      group_by: "",
      notice:
        "Some saved choices are unavailable with your access and were left out.",
    },
  ];
  const user = mount(false);
  await user.click(screen.getByRole("button", { name: "Search options" }));
  const item = await screen.findByRole("button", {
    name: "Shared work",
  });
  expect(screen.queryByLabelText("Share with everyone")).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Rename Shared work" }),
  ).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Delete Shared work" }),
  ).toBeNull();
  item.focus();
  await user.keyboard("{Enter}");
  expect(apply).toHaveBeenCalledWith(
    {
      filter: "staging",
      domain: undefined,
      search: "ERP",
      search_field: undefined,
      ordering: "name",
      group_by: undefined,
      expanded: undefined,
      favorite: "Shared work",
      favorite_holds: expect.any(String),
    },
    saved[0].notice,
  );
});
it("keeps server write errors visible without losing the entered name", async () => {
  const user = mount();
  failWrite = true;
  await user.click(screen.getByRole("button", { name: "Search options" }));
  await user.click(
    await screen.findByRole("button", { name: "Save current search" }),
  );
  await user.type(
    await screen.findByLabelText("Favourite name"),
    "Keep this name",
  );
  await user.click(screen.getByRole("button", { name: "Save" }));
  const refusal = await screen.findByRole("dialog", { name: "Not allowed" });
  expect(refusal.textContent).toContain("You cannot change this filter.");
  expect(
    (screen.getByLabelText("Favourite name") as HTMLInputElement).value,
  ).toBe("Keep this name");
});
it("hides and resets columns in declared order by keyboard with axe and focus return", async () => {
  const user = mount();
  const trigger = screen.getByRole("button", { name: "Optional columns" });
  trigger.focus();
  await user.keyboard("{Enter}");
  const type = await screen.findByRole("checkbox", { name: "Type" });
  expect((await axe.run(document.body)).violations).toEqual([]);
  type.focus();
  await user.keyboard(" ");
  await waitFor(() => expect(columns).toEqual(["name", "project"]));
  expect(screen.queryByRole("button", { name: /Earlier|Later/ })).toBeNull();
  const reset = screen.getByRole("button", { name: "Reset columns" });
  reset.focus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(columns).toEqual(defaults));
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(trigger));
});

it("names the record that the address narrows the list to, and lets it go", async () => {
  const change = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL | string) =>
      String(input).endsWith("/source.branch/7")
        ? new Response(JSON.stringify({ id: 7, name: "main" }))
        : new Response("{}", { status: 404 }),
    ),
  );
  const services = createServices(startData);
  const named = (key: string, label: string) => ({
    key,
    label,
    endpoint: `/api/v1/models/source.${key}/`,
    title: "name",
  });
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ListToolbar
          label="Commits"
          node={{
            type: "list",
            key: "commits.list",
            label: "Commits",
            address_filters: [
              named("branch", "Branch"),
              named("repository", "Repository"),
            ],
          }}
          filters={[{ type: "filter", key: "on_branch", label: "On a branch" }]}
          params={new URLSearchParams("branch=7&repository=4&filter=on_branch")}
          start={0}
          change={change}
          step={vi.fn()}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const cross = await screen.findByRole("button", {
    name: "Remove filter: Branch: main",
  });
  // a record this person may not read is not named
  await screen.findByRole("button", { name: "Remove filter: Repository" });
  await userEvent.click(cross);
  expect(change).toHaveBeenCalledWith({
    branch: undefined,
    favorite: undefined,
  });
  // Backspace takes the person's own filter first
  screen.getByRole("combobox").focus();
  await userEvent.keyboard("{Backspace}");
  expect(change).toHaveBeenLastCalledWith({
    filter: undefined,
    favorite: undefined,
  });
});

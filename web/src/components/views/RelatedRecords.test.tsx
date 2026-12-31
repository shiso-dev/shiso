/** The tab of a record with the table of the records that belong to it: the other model's own
 * columns, links that keep the trail, and Add with this record filled in. */
import { beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { FormView } from "./FormView";
import type { ViewNode } from "../../lib/view-types";

const read = vi.fn();
const navigate = vi.fn();
const crumbs = [
  { label: "Projects", href: "/projects" },
  { label: "Webshop", href: "/projects/3" },
];
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({
    pathname: "/projects/3",
    searchStr: "",
    href: "/projects/3",
    hash: "",
    state: { breadcrumbs: crumbs },
  }),
}));
vi.mock("@tanstack/react-router", () => ({
  useNavigate: () => navigate,
  Link: ({
    to,
    children,
    onClick,
  }: {
    to: string;
    children: ReactNode;
    onClick?: (event: React.MouseEvent) => void;
  }) => (
    <a href={to} onClick={onClick}>
      {children}
    </a>
  ),
}));
vi.mock("../PageFrame", () => ({ useRecordFrameHost: () => null }));
vi.mock("../../api/client", async (original) => ({
  ...(await original<object>()),
  readJSON: (...args: unknown[]) => read(...args),
}));

const related = {
  endpoint: "/api/v1/models/source.repository/",
  label: "Repositories",
  card: { title: "address", statuses: "state", time: "checked_at", looks: {} },
  list: {
    type: "list",
    key: "repositories.list",
    label: "Repositories",
    children: [
      { type: "field", key: "address", field: "address", label: "Address" },
      { type: "field", key: "use_label", field: "use_label", label: "Use" },
    ],
  },
};
const row = {
  id: 7,
  address: "git@git.example.com:acme/x.git",
  use_label: "Main",
};
const form = (create: boolean): ViewNode => ({
  type: "form",
  key: "projects.form",
  label: "Project",
  title: "name",
  children: [
    {
      type: "tab",
      key: "repositories",
      label: "Repositories",
      children: [
        {
          type: "field",
          key: "id",
          field: "id",
          label: "Repositories",
          widget: "related_records",
          route: "/repositories",
          target_filter: "project",
          ordering: "use,address",
          table: true,
          related: {
            ...related,
            list: { ...related.list, route_field: routeField },
            ...(create && { create }),
          },
          help: "Add the repository that holds this project's modules.",
        },
      ],
    },
  ],
});
let rows: unknown[];
let routeField: string | undefined;

beforeEach(() => {
  vi.clearAllMocks();
  rows = [row];
  routeField = undefined;
  read.mockImplementation(() =>
    Promise.resolve({
      count: rows.length,
      next: null,
      previous: null,
      results: rows,
    }),
  );
});
const mount = ({ creating = false, create = true } = {}) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <FormView
        node={form(create)}
        record={creating ? { id: "new" } : { id: 3, name: "Webshop" }}
        declaredActions={[]}
        run={() => undefined}
        creating={creating}
      />
    </QueryClientProvider>,
  );

it("lists the records that belong to this one, in the other model's own columns", async () => {
  mount();
  expect(screen.getByRole("tab", { name: "Repositories" })).toBeTruthy();
  expect(await screen.findByText(row.address)).toBeTruthy();
  expect(screen.getByRole("columnheader", { name: "Use" })).toBeTruthy();
  expect(read.mock.calls.map(([path]) => String(path))).toEqual([
    "/api/v1/models/source.repository/?project=3&ordering=use%2Caddress&page_size=100",
  ]);
});

it("a row opens the record and keeps the trail", async () => {
  mount();
  await userEvent.click(await screen.findByText(row.address));
  expect(navigate).toHaveBeenCalledTimes(1);
  const target = navigate.mock.calls[0][0];
  expect(target.to).toBe("/repositories/7");
  expect(target.state.breadcrumbs).toEqual([
    ...crumbs,
    { label: row.address, href: "/repositories/7" },
  ]);
});

it("a row without a page of its own opens the address it names", async () => {
  routeField = "commits_route";
  rows = [{ ...row, commits_route: "/commits?branch=7" }];
  mount();
  await userEvent.click(await screen.findByText(row.address));
  const target = navigate.mock.calls[0][0];
  expect(target.to).toBe("/commits");
  expect(target.search()).toEqual({ branch: "7" });
  expect(target.state.breadcrumbs.at(-1)).toEqual({
    label: row.address,
    href: "/commits?branch=7",
  });
});

it("Add opens a new record with this one filled in", async () => {
  rows = [];
  mount();
  expect(
    await screen.findByText(
      "Add the repository that holds this project's modules.",
    ),
  ).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  const target = navigate.mock.calls[0][0];
  expect(target.to).toBe("/repositories/new");
  expect(target.search()).toEqual({ project: "3" });
  expect(target.state.prefill).toEqual({ project_name: "Webshop" });
});

it("asks nobody to add what they may not add", async () => {
  rows = [];
  mount({ create: false });
  expect(await screen.findByText("No repositories yet.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add" })).toBeNull();
});

it("a project that is not saved yet has no tab of saved records, and asks for nothing", () => {
  mount({ creating: true });
  expect(screen.queryByRole("tab", { name: "Repositories" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add" })).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

it("says so when the list cannot be read", async () => {
  read.mockRejectedValue(new Error("no"));
  mount();
  expect(
    await screen.findByText("Could not load the repositories."),
  ).toBeTruthy();
});

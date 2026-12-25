/** The branch an environment follows: chosen, changed and removed in a small dialog, by whoever
 * manages the source of its project. */
import type { ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { FieldValue } from "./Fields";
import "./CodeBranch";

const read = vi.fn();
const write = vi.fn();
const navigate = vi.fn();
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ state: {} }),
}));
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<object>()),
  Link: ({ to, children }: { to: string; children: ReactNode }) => (
    <a href={to}>{children}</a>
  ),
  useNavigate: () => navigate,
}));
vi.mock("../../lib/prefetch", () => ({
  usePrefetch: () => ({ onPath: () => ({}) }),
}));
const queryClient = new QueryClient();
vi.mock("../../lib/services", () => ({
  useServices: () => ({ queryClient, startData: { csrf_token: "token" } }),
}));
vi.mock("../../api/client", async (original) => ({
  ...(await original<object>()),
  readJSON: (...args: unknown[]) => read(...args),
  writeJSON: (...args: unknown[]) => write(...args),
}));

const none = {
  id: null,
  branch: null,
  name: "",
  gone: false,
  repository: 4,
  has_branches: true,
  can_choose: true,
};
const main = { ...none, id: 9, branch: 2, name: "main" };
const mount = (choice: object) =>
  render(
    <QueryClientProvider client={queryClient}>
      <FieldValue
        node={{
          type: "field",
          key: "branch_choice",
          field: "branch_choice",
          label: "Branch",
          widget: "code_branch",
        }}
        record={{ id: 1, project: 7, branch_choice: choice }}
      />
    </QueryClientProvider>,
  );
const open = async () => {
  await userEvent.click(screen.getByRole("button", { name: "Choose branch" }));
  return screen.findByRole("combobox", { name: "Branch" });
};

beforeEach(() => {
  vi.clearAllMocks();
  queryClient.clear();
  write.mockResolvedValue({});
  read.mockResolvedValue({
    count: 1,
    next: null,
    previous: null,
    results: [{ id: 3, name: "19.0-shop" }],
  });
});

it("offers only the branches this repository still has, and saves the first choice", async () => {
  mount(none);
  expect(screen.getByText("No branch chosen yet")).toBeTruthy();
  await userEvent.type(await open(), "shop");
  await userEvent.click(
    await screen.findByRole("option", { name: "19.0-shop" }),
  );
  const asked = new URL(String(read.mock.calls[0][0]), "http://x");
  expect(asked.pathname).toBe("/api/v1/models/source.branch/");
  expect(asked.searchParams.get("repository")).toBe("4");
  expect(asked.searchParams.get("filter")).toBe("present");
  await userEvent.click(screen.getByRole("button", { name: "Choose" }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  expect(write.mock.calls[0]).toEqual([
    "/api/v1/models/source.environmentbranch/",
    "POST",
    "token",
    { environment: 1, branch: 3 },
  ]);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("changes the choice there is", async () => {
  mount(main);
  const field = await open();
  await userEvent.clear(field);
  await userEvent.type(field, "shop");
  await userEvent.click(
    await screen.findByRole("option", { name: "19.0-shop" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Choose" }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  expect(write.mock.calls[0].slice(0, 2)).toEqual([
    "/api/v1/models/source.environmentbranch/9",
    "PATCH",
  ]);
  expect(write.mock.calls[0][3]).toEqual({ branch: 3 });
});

it("a name that was typed and not picked never takes the branch away", async () => {
  mount(main);
  const field = await open();
  const dialog = within(screen.getByRole("dialog"));
  expect(document.activeElement).toBe(field);
  await userEvent.clear(field);
  // a name that fits no branch: one that fits is taken, as in every record field
  read.mockResolvedValue({ count: 0, next: null, previous: null, results: [] });
  await userEvent.type(field, "99.0-gone");
  await userEvent.tab();
  expect(await dialog.findByText("Choose one from the list.")).toBeTruthy();
  expect(dialog.queryByRole("button", { name: /remove/i })).toBeNull();
  await userEvent.click(dialog.getByRole("button", { name: "Choose" }));
  expect(write).not.toHaveBeenCalled();
});

it("removing the branch is an act of its own, with one question", async () => {
  mount(main);
  await userEvent.click(screen.getByRole("button", { name: "Remove branch" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    dialog.getByText("Without a branch this environment follows no code."),
  ).toBeTruthy();
  expect(write).not.toHaveBeenCalled();
  await userEvent.click(dialog.getByRole("button", { name: "Remove branch" }));
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  expect(write.mock.calls[0].slice(0, 2)).toEqual([
    "/api/v1/models/source.environmentbranch/9",
    "DELETE",
  ]);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("says to fetch first while the repository has no branches", () => {
  mount({ ...none, has_branches: false });
  expect(document.body.textContent).toContain(
    "No branches yet: fetch the repository first.",
  );
  expect(
    screen.getByRole("link", { name: "fetch the repository" }),
  ).toHaveProperty("pathname", "/repositories/4");
  expect(screen.queryByRole("button")).toBeNull();
});

it("a project without a repository gets the button that adds one", async () => {
  mount({ ...none, repository: null, has_branches: false });
  expect(screen.getByText("No main repository yet.")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Add repository" }));
  expect(navigate.mock.calls[0][0].to).toBe("/repositories/new");
  expect(navigate.mock.calls[0][0].search()).toEqual({ project: "7" });
});

it("a deleted branch is named as such; who may not choose has no button", () => {
  mount({ ...main, gone: true, can_choose: false });
  expect(screen.getByText("Deleted at the Git host")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

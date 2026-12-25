import { expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import PermissionsSection from "./PermissionsSection";

// the server sends the first choice too: no override, the role's level applies
const choices = [
  {
    value: "same",
    label: "Same as role",
    description: "Uses the level from this person's role.",
  },
  { value: "none", label: "None" },
  { value: "assigned", label: "Assigned only" },
  { value: "all", label: "All" },
];
function row(capability: string, label: string, over: string | null) {
  return {
    capability,
    label,
    help: `${label} help.`,
    group: "Inventory and logs",
    override: over,
    differs: over !== null,
    choices,
    lines: [
      {
        grant: 7,
        role: "Developer",
        role_level: "assigned",
        effective_level: over ?? "assigned",
      },
    ],
  };
}
const permissions = [
  row("view_inventory", "View inventory", null),
  row("view_logs", "View logs", "all"),
];
const record = {
  id: 3,
  display_name: "Amina",
  grants: [{ id: 7, role_name: "Developer", scope_label: "Acme Trading" }],
  actions: { set_permission: { allowed: true } },
};
function mount(
  rec: Record<string, unknown> = record,
  rows: unknown[] = permissions,
) {
  const services = createServices(startData);
  const write = vi.fn(async () => ({}));
  services.data.write = write as never;
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>
          <PermissionsSection
            value={rows as never}
            record={rec as never}
            node={{} as never}
          />
        </main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return { ...view, write, user: userEvent.setup() };
}
it("shows what the role gives beside each choice, on one line", () => {
  mount();
  expect(screen.getAllByText(/Developer on Acme Trading/)).toHaveLength(1);
  expect(screen.getByText("From Developer on Acme Trading")).toBeTruthy();
  expect(screen.getAllByText("Role: Assigned only")).toHaveLength(2);
  expect(screen.queryByText("Differs from role")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("assigned")).toBeNull();
  const logs = screen.getByRole("button", { name: /^(?!Help: ).*View logs/ });
  expect(logs.textContent).toContain("All");
  expect(
    screen.getByRole("button", { name: /^(?!Help: ).*View inventory/ })
      .textContent,
  ).toContain("Same as role");
});
it("shows one table of its own, a column per access line, when there are several", () => {
  const two = permissions.map((p) => ({
    ...p,
    lines: [
      ...p.lines,
      {
        grant: 8,
        role: "Auditor",
        role_level: "none",
        effective_level: p.override ?? "none",
      },
    ],
  }));
  mount(
    {
      ...record,
      grants: [
        ...record.grants,
        { id: 8, role_name: "Auditor", scope_label: "Everything" },
      ],
    },
    two,
  );
  expect(screen.queryByText(/^From /)).toBeNull();
  expect(screen.queryByText(/^Role: /)).toBeNull();
  const table = screen.getByRole("table");
  const rows = within(table).getAllByRole("row");
  expect(
    rows.map((r) => [...r.children].map((cell) => cell.textContent)),
  ).toEqual([
    ["Permission", "Developer on Acme Trading", "Auditor"],
    ["View inventory", "Assigned only", "None"],
    ["View logs", "All (role: Assigned only)", "All (role: None)"],
  ]);
});
it("raises by keyboard and clears back to Same as role", async () => {
  const { user, write } = mount();
  await user.tab(); // the permission's help icon
  await user.tab();
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("option", { name: "All" }));
  await waitFor(() =>
    expect(write).toHaveBeenCalledWith(
      "/api/v1/models/accounts.user/3/actions/set_permission",
      "POST",
      { capability: "view_inventory", level: "all" },
    ),
  );
  await user.click(
    screen.getByRole("button", { name: /^(?!Help: ).*View logs/ }),
  );
  await user.click(
    within(await screen.findByRole("listbox")).getByRole("option", {
      name: "Same as role",
    }),
  );
  await waitFor(() =>
    expect(write).toHaveBeenCalledWith(
      "/api/v1/models/accounts.user/3/actions/clear_permission",
      "POST",
      { capability: "view_logs" },
    ),
  );
});
it.each([1, 2])(
  "says once in its row which stored level does not count (%i lines)",
  (lines) => {
    const rows = permissions.map((p) => ({
      ...p,
      differs: false,
      lines: Array.from({ length: lines }, (_, n) => ({
        ...p.lines[0],
        grant: 7 + n,
      })),
    }));
    mount(record, rows);
    expect(
      screen.getAllByText(
        "Set on this person: All. Applies again without the Administrator role.",
      ),
    ).toHaveLength(1);
    // the choice shows what applies, not the level that waits
    expect(
      screen.getByRole("button", { name: /^(?!Help: ).*View logs/ })
        .textContent,
    ).toContain("Same as role");
  },
);
it("says a None that does not count nowhere but in that sentence", () => {
  const stored = row("view_logs", "View logs", "none");
  // as the query reads it: under an administrator the other line still says "none"
  mount(record, [
    {
      ...stored,
      differs: false,
      lines: [
        { ...stored.lines[0], role_level: "all", effective_level: "all" },
        { ...stored.lines[0], grant: 8, effective_level: "none" },
      ],
    },
  ]);
  const cells = within(screen.getByRole("table")).getAllByRole("cell");
  expect(cells.map((cell) => cell.textContent)).toEqual([
    "All",
    "Assigned only",
  ]);
  expect(screen.getAllByText(/None/, { ignore: "option" })).toHaveLength(1);
});
it("says once why a refused person cannot be changed", () => {
  mount({
    ...record,
    actions: {
      set_permission: { allowed: false, reason: "An administrator is fixed." },
    },
  });
  expect(screen.getAllByText("An administrator is fixed.")).toHaveLength(1);
  expect(
    screen
      .getByRole("button", { name: /^(?!Help: ).*View logs/ })
      .hasAttribute("disabled"),
  ).toBe(true);
});
it("has no accessibility violations", async () => {
  const { container } = mount();
  expect((await axe.run(container)).violations).toEqual([]);
});

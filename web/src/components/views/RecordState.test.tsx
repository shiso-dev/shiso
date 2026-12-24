import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ViewNode } from "../../lib/view-types";
import { FormView } from "./FormView";

vi.mock("@tanstack/react-router", () => ({
  useRouter: () => undefined,
  useLocation: () => ({ pathname: "/", hash: "", state: {} }),
  useNavigate: () => () => Promise.resolve(),
  Link: () => null,
}));
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ pathname: "/", hash: "", state: {} }),
}));

afterEach(cleanup);

const FORM = {
  type: "form",
  key: "form",
  label: "Incident",
  title: "name",
  children: [
    {
      type: "header",
      key: "header",
      children: [
        {
          type: "statusbar",
          key: "state",
          field: "state",
          stages: ["open", "acknowledged", "recovered"],
        },
      ],
    },
  ],
} as unknown as ViewNode;

const draw = (record: Record<string, unknown>, creating = false) =>
  render(
    <FormView
      node={FORM}
      record={{ id: 1, name: "One", ...record } as never}
      declaredActions={[]}
      run={() => undefined}
      creating={creating}
    />,
  );

it("hands the record to the tracker, which skips the step nobody took", () => {
  draw({ state: "recovered", acknowledged_at: null });
  const step = screen.getByText("acknowledged").closest("li")!;
  expect(step.dataset.state).toBe("not started");
});

it("says that an archived record is archived", () => {
  draw({ active: false });
  expect(screen.getByText("Archived")).toBeTruthy();
});

it.each([
  ["an active record", { active: true }, false],
  ["a record that cannot be archived", {}, false],
  [
    "an inactive client, which says it its own way",
    { is_active: false },
    false,
  ],
  ["a new record", { active: false }, true],
])("does not say Archived for %s", (_, record, creating) => {
  draw(record, creating);
  expect(screen.queryByText("Archived")).toBeNull();
});

it("shows the help of the title field beside the title, read or new", () => {
  const group = {
    type: "group",
    key: "details",
    children: [
      { type: "field", key: "name", field: "name", label: "Name", help: "So." },
      { type: "field", key: "use", field: "use", label: "Use" },
    ],
  };
  const node = { ...FORM, children: [group] } as unknown as ViewNode;
  for (const creating of [false, true]) {
    render(
      <FormView
        node={node}
        record={{ id: 1, name: "One", use: "main" } as never}
        declaredActions={[]}
        run={() => undefined}
        creating={creating}
      />,
    );
    const help = screen.getByRole("button", { name: "Help: Name" });
    expect(help.closest("[data-title-stack]")).toBeTruthy();
    expect(help.closest("h1")).toBeNull();
    cleanup();
  }
});

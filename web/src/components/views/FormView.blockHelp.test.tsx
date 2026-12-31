import { expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { fields } from "./Fields";
import { FormView } from "./FormView";

vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ pathname: "/service-accounts/1", hash: "" }),
}));
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn() }));
fields.add("probe_block", () => <p>the lines</p>);

const group = (key: string, label: string, child: object) => ({
  type: "group",
  key,
  label,
  children: [{ type: "field", key: child && key, ...child }],
});

it("puts the help of a block behind its group's heading", () => {
  render(
    <FormView
      node={
        {
          type: "form",
          key: "form",
          label: "Service account",
          children: [
            group("details", "Details", { field: "owner", label: "Owner" }),
            group("access", "Access", {
              field: "grants",
              label: "Access",
              widget: "probe_block",
              block: true,
              help: "Never more than its owner.",
            }),
          ],
        } as never
      }
      record={{ id: 1, name: "svc-ci", owner: "ana", grants: [] } as never}
      declaredActions={[]}
      run={() => {}}
    />,
  );
  const heading = screen.getByRole("heading", { name: /Access/ });
  expect(
    within(heading).getByRole("button", { name: "Help: Access" }),
  ).toBeTruthy();
});

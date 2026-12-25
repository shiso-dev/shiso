import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { fields } from "./Fields";
import { FormView } from "./FormView";

vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ pathname: "/environments/1", hash: "" }),
}));
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => vi.fn() }));
fields.add("probe_rows", () => <p>the related rows</p>);

it("keeps a related list whose display field belongs to its rows, not to the record", () => {
  render(
    <FormView
      node={
        {
          type: "form",
          key: "form",
          label: "Environment",
          children: [
            {
              type: "tab",
              key: "incidents_tab",
              label: "Incidents",
              children: [
                {
                  type: "field",
                  key: "id",
                  field: "id",
                  widget: "probe_rows",
                  target_filter: "environment",
                  display_field: "event_label",
                },
              ],
            },
          ],
        } as never
      }
      record={{ id: 1, name: "Production" } as never}
      declaredActions={[]}
      run={() => {}}
    />,
  );
  expect(screen.getByText("the related rows")).toBeTruthy();
});

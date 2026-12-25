import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { FieldValue } from "./Fields";
import OperationDialog from "./OperationDialogs";

const record = {
  id: "op-1",
  title: "Deploy on Acme ERP / Production",
  plan_revision: 1,
  needs_code: true,
  targets: [{ type: "environment", id: 4, name: "Production" }],
  also_affects: ["1 other environment that you cannot see"],
};

function mount(data: typeof record = record) {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <OperationDialog verb="approve" record={data} close={() => {}} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
}

it("says what is approved and whom else it affects", async () => {
  mount();
  expect(
    await screen.findByText("Deploy on Acme ERP / Production"),
  ).toBeTruthy();
  expect(screen.getByText("Also affects")).toBeTruthy();
  expect(
    screen.getByText("1 other environment that you cannot see"),
  ).toBeTruthy();
});

it("has no row for others when the change reaches none", async () => {
  mount({ ...record, also_affects: [] });
  await screen.findByRole("dialog");
  expect(screen.queryByText("Also affects")).toBeNull();
});

it("lists several others one by one", async () => {
  const several = ["Al ERP / Production (Al Noor, LLC)", "2 others"];
  mount({ ...record, also_affects: several });
  await screen.findByRole("dialog");
  const items = screen.getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual(several);
});

it("opens with the focus in the code field", async () => {
  mount();
  const field = await screen.findByRole("textbox", { name: /Two-step code/ });
  expect(document.activeElement).toBe(field);
});

const column = (name: string) => ({
  name,
  label: name,
  input: { type: "text" as const, required: false },
});

it("leaves out a column that is empty in every row", () => {
  render(
    <FieldValue
      node={{
        type: "field",
        key: "f",
        field: "f",
        label: "Changes",
        widget: "line_table",
        columns: ["what", "file", "before"].map(column),
      }}
      record={{
        id: 1,
        f: [
          { what: "Restart", file: "", before: [] },
          { what: "Also affects", file: "", before: "" },
        ],
      }}
    />,
  );
  expect(
    screen.getAllByRole("columnheader").map((head) => head.textContent),
  ).toEqual(["what"]);
});

function rows(value: unknown) {
  return render(
    <FieldValue
      node={{
        type: "field",
        key: "p",
        field: "p",
        label: "Latest plan",
        widget: "detail_rows",
      }}
      record={{ id: 1, p: value }}
    />,
  ).container.textContent;
}

it.each([
  [{ shared: 1 }, "Shared1 environment"],
  [{ shared: 3 }, "Shared3 environments"],
  [{ shared: [55] }, "SharedEnvironment ID 55"],
  [{ shared: [55, 56] }, "SharedEnvironment IDs 55, 56"],
  [{ shared: [] }, "SharedNone"],
  [{ digest: "" }, "DigestNot shown"],
])("reads %j", (value, shown) => {
  expect(rows(value)).toBe(shown);
});

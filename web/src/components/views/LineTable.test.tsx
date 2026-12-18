import { useState } from "react";
import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import LineTable from "./LineTable";

const columns = [
  {
    name: "name",
    label: "Name",
    input: { type: "text" as const, required: true, max_length: 100 },
  },
  {
    name: "quantity",
    label: "Quantity",
    input: { type: "number" as const, required: true, min_value: 1 },
  },
];
function mount(initial: Record<string, unknown>[] = [], errors?: unknown) {
  const changed = vi.fn();
  function Harness() {
    const [value, setValue] = useState(initial);
    return (
      <main>
        <LineTable
          id="lines"
          label="Items"
          columns={columns}
          value={value}
          errors={errors}
          onChange={(next) => {
            setValue(next);
            changed(next);
          }}
        />
      </main>
    );
  }
  return { ...render(<Harness />), changed, user: userEvent.setup() };
}
it("adds, edits, reorders and removes rows by keyboard while retaining row identity and order", async () => {
  const { user, changed } = mount();
  expect(screen.getByRole("region", { name: "Items table" }).id).toBe("lines");
  const add = screen.getByRole("button", { name: "Add row" });
  add.focus();
  await user.keyboard("{Enter}");
  const first = screen.getByRole("textbox", { name: "Row 1 Name" });
  expect(document.activeElement).toBe(first);
  await user.type(first, "Alpha");
  await user.type(
    screen.getByRole("spinbutton", { name: "Row 1 Quantity" }),
    "2",
  );
  await user.click(add);
  const second = screen.getByRole("textbox", { name: "Row 2 Name" });
  const secondId = second.id;
  await user.type(second, "Beta");
  await user.type(
    screen.getByRole("spinbutton", { name: "Row 2 Quantity" }),
    "3",
  );
  screen.getByRole("button", { name: "Move row 2 up" }).focus();
  await user.keyboard("{Enter}");
  const moved = screen.getByRole("textbox", { name: "Row 1 Name" });
  expect(moved.id).toBe(secondId);
  expect(document.activeElement).toBe(moved);
  expect(changed.mock.lastCall?.[0]).toEqual([
    { name: "Beta", quantity: 3 },
    { name: "Alpha", quantity: 2 },
  ]);
  screen.getByRole("button", { name: "Remove Beta" }).focus();
  await user.keyboard("{Enter}");
  expect(document.activeElement).toBe(first);
  expect(changed.mock.lastCall?.[0]).toEqual([{ name: "Alpha", quantity: 2 }]);
  await user.click(screen.getByRole("button", { name: "Remove Alpha" }));
  expect(document.activeElement).toBe(add);
  expect(changed.mock.lastCall?.[0]).toEqual([]);
});
it("associates row errors with inputs, retains unknown errors and focuses the first invalid field", async () => {
  const { container, user } = mount(
    [
      { name: "", quantity: 0 },
      { name: "Other", quantity: 1 },
    ],
    [
      {
        name: ["Enter a name."],
        quantity: ["Use at least 1."],
        unknown: { detail: ["Keep this message."] },
      },
      {},
    ],
  );
  const field = screen.getByRole("textbox", { name: "Row 1 Name" });
  await waitFor(() => expect(document.activeElement).toBe(field));
  expect(field.getAttribute("aria-invalid")).toBe("true");
  expect(
    document.getElementById(field.getAttribute("aria-describedby")!)
      ?.textContent,
  ).toBe("Enter a name.");
  expect(screen.getByText(/Keep this message/)).toBeTruthy();
  expect((await axe.run(container)).violations).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Move row 1 down" }));
  expect(screen.getByRole("textbox", { name: "Row 2 Name" })).toBe(field);
  expect(field.getAttribute("aria-invalid")).toBe("true");
});
it("supports dictionary row errors and field-level errors without losing messages", () => {
  const { rerender } = render(
    <LineTable
      id="lines"
      label="Items"
      columns={columns}
      value={[{ name: "", quantity: 0 }]}
      errors={{
        0: { name: ["Required name."] },
        non_field_errors: ["Review these items."],
      }}
      onChange={() => {}}
    />,
  );
  expect(screen.getByText("Required name.")).toBeTruthy();
  expect(screen.getByText(/Review these items/)).toBeTruthy();
  rerender(
    <LineTable
      id="lines"
      label="Items"
      columns={columns}
      value={[]}
      errors={["Add at least one item."]}
      onChange={() => {}}
    />,
  );
  expect(screen.getByText(/Add at least one item/)).toBeTruthy();
});
it("draws no Move buttons when the rows have no saved order", () => {
  render(
    <LineTable
      id="lines"
      label="People"
      columns={columns}
      value={[
        { name: "A", quantity: 1 },
        { name: "B", quantity: 2 },
      ]}
      reorderable={false}
      onChange={() => {}}
    />,
  );
  expect(screen.queryByRole("button", { name: /Move row/ })).toBeNull();
  expect(screen.getAllByRole("button", { name: /^Remove / })).toHaveLength(2);
});
it("removes with a named icon button, hides its column heading, and reads Add plus the declared word", () => {
  render(
    <LineTable
      id="lines"
      label="People"
      singular="person"
      columns={columns}
      value={[{ name: "Layla Said", quantity: 1 }]}
      onChange={() => {}}
    />,
  );
  const remove = screen.getByRole("button", { name: "Remove Layla Said" });
  expect(remove.textContent).toBe("");
  expect(remove.querySelector("svg")).not.toBeNull();
  expect(screen.getByText("Row actions").className).toMatch(/sr/);
  expect(screen.getByRole("button", { name: "Add person" })).toBeTruthy();
});

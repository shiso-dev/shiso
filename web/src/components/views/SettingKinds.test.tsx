import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FieldInput } from "./FieldInput";
import type { RecordForm } from "../../lib/use-record-form";
import type { ViewNode } from "../../lib/view-types";

function draw(input: Record<string, unknown>, value: unknown) {
  const set = vi.fn();
  const form = {
    prefix: "f",
    values: { value },
    errors: { fields: {}, alert: [] },
    rawErrors: {},
    pending: false,
    set,
  } as unknown as RecordForm;
  const node = {
    type: "field",
    key: "value",
    field: "value",
    label: "Value",
    input: { type: "text", required: false, ...input },
  } as unknown as ViewNode;
  render(<FieldInput node={node} form={form} />);
  return set;
}

it.each(["true", "1", "TRUE"])("ticks the box for the stored %s", (stored) => {
  draw({ type: "checkbox" }, stored);
  expect(screen.getByRole<HTMLInputElement>("checkbox").checked).toBe(true);
});

it("sends a yes or no as the word the API takes", async () => {
  const set = draw({ type: "checkbox" }, "false");
  expect(screen.getByRole<HTMLInputElement>("checkbox").checked).toBe(false);
  await userEvent.click(screen.getByRole("checkbox"));
  expect(set).toHaveBeenCalledWith("value", "true");
});

it("still sends a boolean for a yes or no of a record", async () => {
  const set = draw({ type: "checkbox" }, false);
  await userEvent.click(screen.getByRole("checkbox"));
  expect(set).toHaveBeenCalledWith("value", true);
});

it("asks for digits and keeps the text", async () => {
  const set = draw({ inputmode: "numeric" }, "");
  const field = screen.getByRole("textbox");
  expect(field.getAttribute("inputmode")).toBe("numeric");
  await userEvent.type(field, "7");
  expect(set).toHaveBeenCalledWith("value", "7");
});

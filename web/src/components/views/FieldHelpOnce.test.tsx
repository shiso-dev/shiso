// A field is explained once: the view's help stands for the field's own help text (as in Odoo).
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { RecordForm } from "../../lib/use-record-form";
import type { ViewNode } from "../../lib/view-types";
import { FieldInput } from "./FieldInput";

const form = {
  prefix: "t",
  values: { password: "" },
  errors: { fields: {}, alert: [] },
  rawErrors: {},
  pending: false,
  set: () => undefined,
} as unknown as RecordForm;
const node = (help?: string): ViewNode => ({
  type: "field",
  key: "password",
  label: "Password",
  field: "password",
  input: { type: "text", required: false, help_text: "Write only." },
  help,
});

it("shows the field's help text where the view gives no help", () => {
  render(<FieldInput node={node()} form={form} />);
  expect(screen.getByText("Write only.")).toBeTruthy();
  expect(screen.getByRole("textbox").getAttribute("aria-describedby")).toBe(
    "t-password-hint",
  );
});

it("leaves it out where the view explains the field itself", () => {
  render(<FieldInput node={node("Never shown again.")} form={form} />);
  expect(screen.queryByText("Write only.")).toBeNull();
  expect(screen.getByRole("textbox").getAttribute("aria-describedby")).toBe(
    "t-password-help",
  );
});

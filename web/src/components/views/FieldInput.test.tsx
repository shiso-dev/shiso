import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { RecordForm } from "../../lib/use-record-form";
import type { ViewNode } from "../../lib/view-types";
import { FieldInput, InputLabel } from "./FieldInput";

const node = (required: boolean): ViewNode => ({
  type: "field",
  key: "name",
  label: "Server name",
  field: "name",
  input: { type: "text", required },
});
const form = (error?: string) =>
  ({
    prefix: "t",
    values: { name: "alpha" },
    errors: { fields: error ? { name: [error] } : {}, alert: [] },
    rawErrors: {},
    pending: false,
    set: () => undefined,
  }) as unknown as RecordForm;

it("a mandatory label carries an asterisk hidden from assistive technology", () => {
  render(<InputLabel node={node(true)} form={form()} />);
  const label = screen.getByText("Server name", { exact: false });
  expect(label.getAttribute("data-required")).toBe("true");
  const mark = label.querySelector("[aria-hidden=true]");
  expect(mark?.textContent?.trim()).toBe("*");
});

it("an optional label has no mandatory mark", () => {
  render(<InputLabel node={node(false)} form={form()} />);
  expect(screen.getByText("Server name").hasAttribute("data-required")).toBe(
    false,
  );
});

it("an error tints the field and says why with its icon", () => {
  const { container } = render(
    <FieldInput node={node(false)} form={form("Use letters only.")} />,
  );
  expect(container.firstElementChild?.getAttribute("data-state")).toBe("error");
  expect(screen.getByRole("textbox").getAttribute("aria-invalid")).toBe("true");
  expect(screen.getByText("Use letters only.").dataset.tone).toBe("error");
});

it("an issue is a warning, not an error", () => {
  const { container } = render(
    <FieldInput node={node(false)} form={form()} issue="May be stale." />,
  );
  expect(container.firstElementChild?.getAttribute("data-state")).toBe("issue");
  expect(screen.getByText("May be stale.").dataset.tone).toBe("issue");
  expect(screen.getByRole("textbox").getAttribute("aria-invalid")).toBeNull();
});

it("a read-only field is plain text with no input", () => {
  render(<FieldInput node={node(false)} form={form()} readOnly />);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("alpha")).toBeTruthy();
});

it("a title shows its name without the parent's prefix and keeps the stored name until typed over", () => {
  const stored = {
    ...form(),
    values: { name: "Acme ERP / Production" },
  } as unknown as RecordForm;
  const { rerender } = render(
    <FieldInput node={node(false)} form={stored} title parent="Acme ERP" />,
  );
  const input = screen.getByRole("textbox") as HTMLInputElement;
  expect(input.value).toBe("Production");
  expect(stored.values.name).toBe("Acme ERP / Production");
  rerender(<FieldInput node={node(false)} form={stored} title parent="Beta" />);
  expect(input.value).toBe("Acme ERP / Production");
});

it("a read-only choice shows its label, not the stored value", () => {
  const level: ViewNode = {
    ...node(false),
    input: {
      type: "select",
      required: false,
      choices: [{ value: "assigned", label: "Assigned only" }],
    },
  };
  const stored = {
    ...form(),
    values: { name: "assigned" },
  } as unknown as RecordForm;
  render(<FieldInput node={level} form={stored} readOnly />);
  expect(screen.getByText("Assigned only")).toBeTruthy();
  expect(screen.queryByText("assigned")).toBeNull();
});

it("a secret value is a new-password input and no other input invites a saved login", () => {
  const secret = { ...node(false), input: { type: "password" } } as ViewNode;
  const { rerender } = render(<FieldInput node={secret} form={form()} />);
  expect(document.querySelector("input")?.getAttribute("autocomplete")).toBe(
    "new-password",
  );
  rerender(<FieldInput node={node(false)} form={form()} />);
  expect(document.querySelector("input")?.getAttribute("autocomplete")).toBe(
    "off",
  );
});

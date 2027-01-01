/** A refusal by role is not drawn; the state's refusal stays grey with its reason. */
import { afterEach, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { ActionButton } from "./ActionButton";
import { RecordActions } from "./RecordActions";
import { actionWords } from "../../lib/action-words";
import type { ViewNode } from "../../lib/view-types";

const button: ViewNode = {
  type: "button",
  key: "revoke",
  action: "revoke",
  label: "Revoke",
  kind: "menu",
} as ViewNode;
const refused = (extra: object) => ({
  id: 1,
  actions: { revoke: { allowed: false, reason: "No.", ...extra } },
});
afterEach(() => document.getElementById("record-actions")?.remove());

it("draws nothing for a refusal by role", () => {
  render(
    <ActionButton
      node={button}
      record={refused({ hidden: true })}
      run={() => {}}
    />,
  );
  expect(screen.queryByRole("button")).toBeNull();
});

it("keeps a refusal by state grey with its reason", () => {
  render(<ActionButton node={button} record={refused({})} run={() => {}} />);
  expect(screen.getByRole("button").getAttribute("aria-disabled")).toBe("true");
  expect(screen.getByText("No.")).toBeTruthy();
});

it("draws no gear when the role may use none of its items", () => {
  const host = document.body.appendChild(document.createElement("span"));
  host.id = "record-actions";
  render(
    <RecordActions
      nodes={[button]}
      record={refused({ hidden: true })}
      run={() => {}}
    />,
  );
  expect(screen.queryByRole("button", { name: "Record actions" })).toBeNull();
});

it("says a record was archived and unarchived", () => {
  expect(actionWords("archive", "Archive", "Out").toast).toBe(
    "Out was archived.",
  );
  expect(actionWords("unarchive", "Unarchive", "Out").toast).toBe(
    "Out was unarchived.",
  );
});

it("says a service was marked as gone", () => {
  expect(actionWords("accept_change", "Mark as gone", "odoo").toast).toBe(
    "Marked as gone.",
  );
});

import { useRef } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { useRecordForm } from "../../lib/use-record-form";
import type { ModelConfig, ViewMetadata, ViewNode } from "../../lib/view-types";
import { FieldInput } from "./FieldInput";
import { ErrorSummary, useFocusProblems } from "./FormErrors";

vi.mock("../../lib/services", () => ({
  useServices: () => ({
    startData: { csrf_token: "t" },
    queryClient: {
      setQueryData: () => undefined,
      invalidateQueries: () => Promise.resolve(),
    },
  }),
}));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const field = (name: string, label: string, input: object): ViewNode => ({
  type: "field",
  key: name,
  field: name,
  label,
  input: { type: "text", required: false, ...input },
});
const nodes = [
  field("use", "Use", {
    type: "select",
    choices: [{ value: "main", label: "Main" }],
  }),
  field("name", "Name", {}),
  field("address", "Address", {}),
];
const metadata = {
  create: { allowed: true },
  form: { type: "form", key: "form", label: "Repository", children: nodes },
} as ViewMetadata;

function Form() {
  const form = useRecordForm({
    config: { endpoint: "/api/v1/models/source.repository/" } as ModelConfig,
    metadata,
    defaults: { use: "main" },
  });
  const root = useRef<HTMLFormElement>(null);
  useFocusProblems(root, form);
  return (
    <form ref={root}>
      <ErrorSummary form={form} />
      {nodes.map((node) => (
        <FieldInput key={node.key} node={node} form={form} />
      ))}
      <button type="button" onClick={() => void form.save()}>
        Save
      </button>
    </form>
  );
}

async function refused(detail: object) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(detail), { status: 400 })),
  );
  render(<Form />);
  await userEvent.click(screen.getByText("Save"));
  await act(() => new Promise((done) => requestAnimationFrame(done)));
}

it("a refused choice is marked like every refused field and takes the cursor", async () => {
  await refused({ use: ["Choose Submodule."] });
  const choice = screen.getByRole("button", { name: /Use/ });
  expect(choice.getAttribute("aria-invalid")).toBe("true");
  expect(document.activeElement).toBe(choice);
  const box = choice.closest("[data-state]")!;
  expect(box.getAttribute("data-state")).toBe("error");
  // the icon at the end of the field, beside the one under it
  expect(box.querySelector('[data-tone="error"] > svg')).toBeTruthy();
  expect(box.querySelectorAll('[data-tone="error"]')).toHaveLength(2);
});

it("the error of a field goes when that field is changed, and only that one", async () => {
  await refused({ name: ["Name is taken."], address: ["Address is taken."] });
  const [first, second] = screen.getAllByRole<HTMLInputElement>("textbox");
  expect(document.activeElement).toBe(first);
  await userEvent.click(second);
  await userEvent.keyboard("x");
  expect(screen.queryByText("Address is taken.")).toBeNull();
  expect(screen.queryByText(/Address is taken/)).toBeNull();
  expect(second.getAttribute("aria-invalid")).toBeNull();
  expect(first.getAttribute("aria-invalid")).toBe("true");
  expect(screen.getByRole("alert").textContent).toContain("Name is taken.");
  // the cursor stays where the person types
  expect(document.activeElement).toBe(second);
});

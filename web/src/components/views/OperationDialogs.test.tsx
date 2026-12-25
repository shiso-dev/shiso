import { expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { WriteError } from "../../api/client";
import { reportError } from "../../lib/error-routing";
import OperationDialog from "./OperationDialogs";
import { BlockedResources } from "./BlockedResources";
import { ProgressTracker } from "./ProgressTracker";

vi.mock("../../lib/error-routing", async (original) => {
  const actual = await original<typeof import("../../lib/error-routing")>();
  return { ...actual, reportError: vi.fn(actual.reportError) };
});

const record = {
  id: "op-1",
  plan_revision: 2,
  targets: [
    { type: "environment", id: 4, name: "Acme live", production: true },
  ],
  latest_plan: { content: { arguments: { name: "marker-a" } } },
  blocked_resources: ["host:3"],
  actions: { reconcile: { allowed: true } },
};
function mount(
  ui: (done: () => void) => React.ReactElement,
  write?: (...args: unknown[]) => unknown,
) {
  const services = createServices(startData);
  const send = vi.fn(write ?? (async () => ({})));
  services.data.write = send as never;
  const done = vi.fn();
  const view = render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <main>{ui(done)}</main>
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return {
    ...view,
    user: userEvent.setup(),
    send,
    done,
  };
}
const dialog =
  (verb: string, data = record) =>
  (done: () => void) => (
    <OperationDialog verb={verb} record={data} close={done} />
  );

it.each([
  ["reject", "Reject", "Reason"],
  ["cancel", "Cancel operation", "Reason"],
  ["fail", "Close as failed", "Note"],
])(
  "%s needs its %s text before anything is sent",
  async (verb, button, label) => {
    const { user, send } = mount(dialog(verb));
    await user.click(await screen.findByRole("button", { name: button }));
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByText(`Write the ${label.toLowerCase()}.`)).toBeTruthy();
    await user.type(
      screen.getByRole("textbox", { name: new RegExp(label) }),
      "  Wrong client  ",
    );
    await user.click(screen.getByRole("button", { name: button }));
    await waitFor(() =>
      expect(send).toHaveBeenCalledWith(
        `/api/v1/models/operations.operation/op-1/actions/${verb}`,
        "POST",
        verb === "fail" ? { note: "Wrong client" } : { reason: "Wrong client" },
      ),
    );
  },
);
it("shows the target and the Production label before the reason field", async () => {
  mount(dialog("reject"));
  const target = await screen.findByText("Acme live");
  const field = screen.getByRole("textbox", { name: /Reason/ });
  expect(
    target.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(within(target.parentElement!).getByText("Production")).toBeTruthy();
});
const staging = {
  ...record,
  targets: [{ ...record.targets[0], production: false }],
};
it("approve shows the target first and sends the plan revision it shows", async () => {
  const { user, send } = mount(dialog("approve", staging));
  expect(await screen.findByText("Acme live")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith(
      "/api/v1/models/operations.operation/op-1/actions/approve",
      "POST",
      { plan_revision: 2 },
    ),
  );
});
const asks = { ...record, needs_code: true };
it("approving production asks for the code and shows the server's refusal on that field", async () => {
  const { user, send } = mount(dialog("approve", asks), async () => {
    throw new WriteError(400, { code: ["That code is not right."] });
  });
  const field = await screen.findByRole("textbox", { name: /Two-step code/ });
  expect(field.getAttribute("inputmode")).toBe("numeric");
  expect(field.getAttribute("autocomplete")).toBe("one-time-code");
  await user.type(field, " 123456 ");
  await user.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith(
      "/api/v1/models/operations.operation/op-1/actions/approve",
      "POST",
      {
        plan_revision: 2,
        code: "123456",
      },
    ),
  );
  expect(await screen.findByText("That code is not right.")).toBeTruthy();
  expect(field.getAttribute("aria-invalid")).toBe("true");
});
it("approving a service operation asks for the code also when its environment is staging now", async () => {
  const service = {
    ...staging,
    action_type: "core.service.restart",
    needs_code: true,
  };
  const { user, send } = mount(dialog("approve", service));
  const field = await screen.findByRole("textbox", { name: /Two-step code/ });
  await user.type(field, "123456");
  await user.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith(
      "/api/v1/models/operations.operation/op-1/actions/approve",
      "POST",
      { plan_revision: 2, code: "123456" },
    ),
  );
});
it.each([
  ["a staging target of any action", staging, true],
  ["a production target", record, false],
  [
    "a service operation",
    { ...staging, action_type: "core.service.restart" },
    false,
  ],
])(
  "approve follows the server about the code: %s",
  async (_, data, needsCode) => {
    const asked = { ...data, needs_code: needsCode };
    const { user, send } = mount(dialog("approve", asked));
    await screen.findByText("Acme live");
    const field = screen.queryByRole("textbox", { name: /Two-step code/ });
    expect(Boolean(field)).toBe(needsCode);
    if (field) await user.type(field, "123456");
    await user.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() =>
      expect(send).toHaveBeenCalledWith(
        "/api/v1/models/operations.operation/op-1/actions/approve",
        "POST",
        { plan_revision: 2, ...(needsCode ? { code: "123456" } : {}) },
      ),
    );
  },
);
it("revise starts from the current arguments and sends the changed ones", async () => {
  const { user, send } = mount(dialog("revise"));
  const box = (await screen.findByRole("textbox", {
    name: /Arguments/,
  })) as HTMLTextAreaElement;
  expect(JSON.parse(box.value)).toEqual({ name: "marker-a" });
  await user.clear(box);
  await user.click(screen.getByRole("button", { name: "Send for approval" }));
  expect(send).not.toHaveBeenCalled();
  await user.type(box, '{{"name": "marker-b"}');
  await user.click(screen.getByRole("button", { name: "Send for approval" }));
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith(
      "/api/v1/models/operations.operation/op-1/actions/revise",
      "POST",
      {
        arguments: { name: "marker-b" },
      },
    ),
  );
});
it("sends a refusal to the shared error dialog and keeps field errors in the dialog", async () => {
  const refusal = new WriteError(409, {
    detail: "Someone else already decided.",
  });
  const { user } = mount(dialog("reject"), async () => {
    throw refusal;
  });
  await user.type(await screen.findByRole("textbox", { name: /Reason/ }), "No");
  await user.click(screen.getByRole("button", { name: "Reject" }));
  await waitFor(() =>
    expect(reportError).toHaveBeenCalledWith(refusal, { fields: true }),
  );
});
it("shows a field error from the server in the dialog", async () => {
  const { user } = mount(dialog("reject"), async () => {
    throw new WriteError(400, { reason: ["Write 1 to 500 characters."] });
  });
  await user.type(await screen.findByRole("textbox", { name: /Reason/ }), "No");
  await user.click(screen.getByRole("button", { name: "Reject" }));
  expect(await screen.findByText(/Write 1 to 500 characters/)).toBeTruthy();
});
it("reconcile asks for a note per blocked resource and refreshes the list", async () => {
  const { user, send } = mount(() => <BlockedResources record={record} />);
  expect(await screen.findByText(/Host 3/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Reconcile" }));
  await user.click(
    await screen.findByRole("button", { name: "Reconcile lease" }),
  );
  expect(send).not.toHaveBeenCalled();
  expect(screen.getByText("Write the note.")).toBeTruthy();
  await user.type(
    screen.getByRole("textbox", { name: /Note/ }),
    "Checked the host",
  );
  await user.click(screen.getByRole("button", { name: "Reconcile lease" }));
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith("/api/v1/leases/reconcile", "POST", {
      resource: "host:3",
      note: "Checked the host",
    }),
  );
});
it("has nothing to show without blocked resources", () => {
  const { container } = mount(() => (
    <BlockedResources record={{ ...record, blocked_resources: [] }} />
  ));
  expect(container.textContent).toBe("");
});
it("has no accessibility violations", async () => {
  mount(dialog("reject"));
  const result = await axe.run(await screen.findByRole("dialog"));
  expect(result.violations).toEqual([]);
});
it("marks a rejected operation at its approval step, not at running", () => {
  const { container } = render(<ProgressTracker value="Rejected" />);
  const steps = [...container.querySelectorAll("li")];
  expect(steps[1].getAttribute("aria-current")).toBe("step");
  expect(steps[1].textContent).toContain("Rejected");
});

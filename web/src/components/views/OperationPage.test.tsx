import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { WriteError } from "../../api/client";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { getNotifications } from "../../lib/notifications";
import { HelpTip } from "../ui/Tooltip";
import { FieldValue } from "./Fields";
import OperationDialog from "./OperationDialogs";
import { ProgressTracker } from "./ProgressTracker";

const record = {
  id: "op-1",
  title: "Restart service on Acme / Production",
  plan_revision: 1,
  needs_code: false,
  targets: [{ type: "environment", id: 4, name: "Production" }],
  also_affects: ["Zulu / Live (Zulu)", "Zulu / Test (Zulu)"],
  also_affects_production: ["Zulu / Live (Zulu)"],
};

async function mount(
  verb: string,
  data: object = record,
  write?: () => Promise<unknown>,
) {
  const services = createServices(startData);
  if (write) services.data.write = write as typeof services.data.write;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <OperationDialog
          verb={verb}
          record={data as typeof record}
          close={() => {}}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return screen.findByRole("dialog");
}

it.each(["approve", "reject", "revise", "cancel", "fail"])(
  "the window %s names its operation",
  async (verb) => {
    await mount(verb);
    expect(screen.getByText("Operation")).toBeTruthy();
    expect(screen.getByText(record.title)).toBeTruthy();
  },
);

it("an incident's window stays as it was", async () => {
  await mount("acknowledge");
  expect(screen.queryByText(record.title)).toBeNull();
});

it.each([
  ["reject", "textbox", /Reason/],
  ["revise", "button", /Send for approval/],
  ["cancel", "textbox", /Reason/],
  ["fail", "textbox", /Note/],
  ["acknowledge", "textbox", /Note/],
  ["approve", "button", /^Approve$/],
])("the window %s opens with the focus", async (verb, role, name) => {
  await mount(verb);
  expect(document.activeElement).toBe(screen.getByRole(role, { name }));
});

it("has all rows of a window in one list, so they share one edge", async () => {
  const dialog = await mount("approve", { ...record, needs_code: true });
  expect(dialog.querySelectorAll("dl")).toHaveLength(1);
});

it("marks production among the others in the window", async () => {
  await mount("approve");
  const [live, test] = screen.getAllByRole("listitem");
  expect(live.textContent).toBe("ProductionZulu / Live (Zulu)");
  expect(test.textContent).toBe("Zulu / Test (Zulu)");
  // the names in their own column, beside the sign's
  expect(live.lastElementChild!.textContent).toBe("Zulu / Live (Zulu)");
  expect(test.lastElementChild!.textContent).toBe("Zulu / Test (Zulu)");
  expect(live.parentElement!.dataset.signed).toBe("true");
});

const refusing = (status: number, detail: object) =>
  vi.fn(async () => {
    throw new WriteError(status, detail);
  });

it("keeps the refusal of a revise in its own window", async () => {
  await mount(
    "revise",
    record,
    refusing(409, { detail: "The plan is the same." }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Send for approval" }),
  );
  expect((await screen.findByRole("alert")).textContent).toBe(
    "The plan is the same.",
  );
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
});

it("sends the window with Enter in the code field, once", async () => {
  const send = vi.fn(() => new Promise(() => {}));
  await mount("approve", { ...record, needs_code: true }, send);
  await userEvent.type(
    screen.getByRole("textbox", { name: /Two-step code/ }),
    "123456{Enter}{Enter}",
  );
  expect(send.mock.calls).toEqual([
    [
      "/api/v1/models/operations.operation/op-1/actions/approve",
      "POST",
      { plan_revision: 1, code: "123456" },
    ],
  ]);
});

it("keeps Enter in a text area for a new line", async () => {
  const send = vi.fn();
  await mount("reject", record, send);
  const reason = screen.getByRole<HTMLTextAreaElement>("textbox", {
    name: /Reason/,
  });
  await userEvent.type(reason, "one{Enter}two");
  expect(reason.value).toBe("one\ntwo");
  expect(send).not.toHaveBeenCalled();
});

it("drops the wrong code's message at the next letter, focus in the field", async () => {
  await mount(
    "approve",
    { ...record, needs_code: true },
    refusing(400, { code: ["Incorrect code."] }),
  );
  const code = screen.getByRole("textbox", { name: /Two-step code/ });
  await userEvent.type(code, "1");
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  await screen.findByText("Incorrect code.");
  expect(document.activeElement).toBe(code);
  await userEvent.type(code, "2");
  expect(screen.queryByText("Incorrect code.")).toBeNull();
});

const field = (
  widget: string,
  value: unknown,
  columns?: string[],
  more?: object,
) =>
  render(
    <FieldValue
      node={{
        type: "field",
        key: "f",
        field: "f",
        label: "Steps",
        widget,
        columns: columns?.map((name) => ({
          name,
          label: name,
          input: { type: "text" as const, required: false },
        })),
      }}
      record={{ id: 1, f: value, ...more }}
    />,
  ).container;

it("marks a production line of the plan", () => {
  const table = field(
    "line_table",
    [
      { what: "Also affects Live", production: true },
      { what: "Also affects Test" },
    ],
    ["what"],
  );
  const cells = [...table.querySelectorAll("td")].map((c) => c.textContent);
  expect(cells[0]).toContain("Production");
  expect(cells[1]).not.toContain("Production");
});

it("shows a step in words with its status", () => {
  const list = field("timeline", [
    {
      type: "core.service.restart",
      title: "Restart service",
      state: "succeeded",
      status_look: { label: "Succeeded", tone: "success", icon: "check" },
    },
  ]);
  expect(list.textContent).toContain("Restart service");
  expect(screen.getByText("Succeeded")).toBeTruthy();
  expect(list.textContent).not.toMatch(/core\.|succeeded/);
});

it("says why a step failed and in which service, never a code word", () => {
  const list = field("timeline", [
    {
      type: "core.service.restart",
      title: "Restart service",
      state: "failed",
      attention_reason: "no_result",
      service: "odoo-19.service",
      message: "Job for odoo-19.service failed.",
      note: "A sentence of the server.",
    },
  ]);
  for (const words of [
    "odoo-19.service",
    "Job for odoo-19.service failed.",
    "A sentence of the server.",
  ])
    expect(list.textContent).toContain(words);
  expect(list.textContent).not.toContain("no_result");
});

it("says unassigned in the words of the plan", () => {
  const rows = field("detail_rows", { unassigned: false });
  expect(rows.textContent).toBe("Not linked to an environmentNo");
});

it.each([
  [true, ["done", "done", "current", "not started"]],
  [false, ["done", "current", "not started", "not started"]],
])("a queued operation, approval standing %s", (passed_approval, states) => {
  const { container } = render(
    <ProgressTracker value="Queued" record={{ id: 1, passed_approval }} />,
  );
  expect(
    [...container.querySelectorAll("li")].map((li) => li.dataset.state),
  ).toEqual(states);
});

it.each([
  [true, /Queued/],
  [false, /Approval/],
])(
  "never calls a queued operation running, approval %s",
  (passed_approval, word) => {
    render(
      <ProgressTracker value="Queued" record={{ id: 1, passed_approval }} />,
    );
    const current = document.querySelector('[aria-current="step"]')!;
    expect(current.textContent).toMatch(word);
    expect(current.textContent).not.toContain("Running");
  },
);

const HOUR = 3_600_000;
const soon = () => new Date(Date.now() + HOUR).toISOString();
const past = () => new Date(Date.now() - HOUR).toISOString();

it.each([
  ["queued", { expires_at: past() }, "ran out"],
  ["waiting_for_approval", {}, "no longer counts"],
  ["queued", { invalidation_reason: "expired" }, "ran out"],
  [
    "failed",
    { invalidated_at: past(), invalidation_reason: "plan_revised" },
    "no longer counts",
  ],
  ["succeeded", { expires_at: past() }, ""],
  ["queued", { valid: true }, ""],
])("an approval of a %s operation: %o", (state, over, word) => {
  const approval = {
    plan_revision: 1,
    approver_display_name: "Sara",
    valid: false,
    invalidated_at: null,
    invalidation_reason: "",
    expires_at: soon(),
    ...over,
  };
  const text = field("timeline", [approval], undefined, { state }).textContent!;
  expect(text).toContain("Revision 1 approved by Sara");
  expect(text.match(/ran out|no longer counts/)?.[0] ?? "").toBe(word);
});

it("opens the help on a click with the mouse, and keeps it open", async () => {
  render(<HelpTip text="What it means." label="Changes" />);
  const user = userEvent.setup();
  const trigger = screen.getByRole("button", { name: "Help: Changes" });
  await user.click(trigger);
  expect(screen.getByRole("tooltip").textContent).toBe("What it means.");
  await user.click(trigger);
  expect(screen.getByRole("tooltip")).toBeTruthy();
});

it.each([
  [1, "The plan did not change."],
  [2, "Plan made again."],
])("revise says whether the plan changed: %s", async (plan_revision, said) => {
  const services = createServices(startData);
  services.data.write = (async () => ({ plan_revision })) as never;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <OperationDialog verb="revise" record={record} close={() => {}} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Send for approval" }),
  );
  await waitFor(() =>
    expect(getNotifications().items.at(-1)?.message).toBe(said),
  );
});

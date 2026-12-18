import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { focusManager } from "@tanstack/react-query";
import axe from "axe-core";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata } from "../../lib/view-types";
import { fields, Time } from "./Fields";
import { RequestState } from "./RequestState";
import { ProgressTracker } from "./ProgressTracker";

const metadata: ViewMetadata = {
  create: {
    allowed: false,
    reason: "Only an administrator can create environments.",
  },
  hash: "renderers",
  actions: [],
  filters: {
    type: "filters",
    key: "filters",
    label: "Filters",
    children: [{ type: "filter", key: "production", label: "Production" }],
  },
  list: {
    type: "list",
    key: "list",
    label: "Environments",
    children: [
      {
        type: "field",
        key: "name",
        field: "name",
        label: "Environment",
        ordering: "name",
      },
      {
        type: "field",
        key: "kind",
        field: "kind",
        label: "Type",
        widget: "environment_type",
      },
    ],
  },
  form: {
    type: "form",
    key: "form",
    label: "Environment",
    title: "name",
    activity: true,
    children: [
      {
        type: "header",
        key: "header",
        label: "Header",
        children: [
          {
            type: "button",
            key: "approve",
            action: "approve",
            label: "Approve operation",
          },
        ],
      },
      {
        type: "group",
        key: "details",
        label: "Environment",
        children: [
          { type: "field", key: "name", field: "name", label: "Name" },
        ],
      },
      {
        type: "tab",
        key: "steps",
        label: "Steps",
        children: [
          {
            type: "field",
            key: "steps-value",
            field: "steps",
            label: "Steps",
            widget: "timeline",
          },
        ],
      },
      {
        type: "tab",
        key: "technical",
        label: "Technical details",
        children: [
          {
            type: "field",
            key: "result",
            field: "result",
            label: "Result",
            widget: "json",
          },
        ],
      },
    ],
  },
};
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  kind: "production",
  steps: [],
  result: { message: "safe" },
  actions: {
    approve: {
      allowed: false,
      reason: "Only an administrator can approve this operation.",
    },
  },
}));
const requests: string[] = [];
beforeAll(warmViews, 60_000);
beforeEach(() => {
  requests.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      requests.push(input.toString());
      if (options?.method && options.method !== "GET")
        throw new Error("A refused action must not write");
      const url = new URL(input.toString());
      if (url.pathname.includes("/view-preferences/"))
        return new Response(
          JSON.stringify({
            columns: metadata.list.children!.map((col) => col.key),
          }),
        );
      const value = url.pathname.includes("/views/")
        ? metadata
        : /tenancy\.environment\/\d+$/.test(url.pathname)
          ? rows.find(
              (row) => row.id === Number(url.pathname.split("/").at(-1)),
            )
          : { count: 2, next: null, previous: null, results: rows };
      return new Response(JSON.stringify(value), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());
it("offers retry after a slow first load", async () => {
  vi.useFakeTimers();
  try {
    const retry = vi.fn();
    render(<RequestState label="environments" retry={retry} />);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledOnce();
  } finally {
    vi.useRealTimers();
  }
});
it("evaluates declared display conditions on header open-actions", async () => {
  const original = metadata.form.children![0].children!;
  metadata.form.children![0].children = [
    ...original,
    {
      type: "button",
      key: "read",
      label: "Browse staging records",
      action: "read",
      open_action: true,
      visible: [["kind", "=", "staging"]],
    },
  ];
  try {
    mount("/environments/1");
    await screen.findByRole("heading", { name: "Environment 1", level: 1 });
    expect(
      screen.queryByRole("button", { name: "Browse staging records" }),
    ).toBeNull();
  } finally {
    metadata.form.children![0].children = original;
  }
});
it.each([
  "Queued",
  "Waiting for approval",
  "Running",
  "Failed",
  "Cancelled",
  "Needs attention",
  "Succeeded",
])(
  "shows %s as accessible progress without repeating the status pill",
  (status) => {
    const { container } = render(<ProgressTracker value={status} />);
    const tracker = screen.getByRole("list", { name: "Progress" });
    expect(within(tracker).getAllByRole("listitem")).toHaveLength(4);
    expect(container.querySelectorAll('[aria-current="step"]')).toHaveLength(
      status === "Succeeded" ? 0 : 1,
    );
    expect(tracker.querySelectorAll("svg").length).toBeGreaterThan(0);
    if (["Failed", "Cancelled", "Needs attention"].includes(status))
      expect(within(tracker).getByText(status)).toBeTruthy();
  },
);
it("puts header chips beside the title inside the sheet, without a single-field tab label", async () => {
  const original = metadata.form.children![0].children!;
  metadata.form.children![0].children = [
    ...original,
    {
      type: "field",
      key: "type",
      field: "kind",
      label: "Type",
      widget: "environment_type",
    },
  ];
  try {
    mount("/environments/1");
    const title = await screen.findByRole("heading", {
      name: "Environment 1",
      level: 1,
    });
    expect(title.closest('[class*="recordTitle"]')?.textContent).toContain(
      "Production",
    );
    expect(screen.getByText("Production")).toBeTruthy();
    expect(title.closest('[class*="sheet"]')).toBeTruthy();
    const panel = screen.getByRole("tabpanel");
    expect(panel.querySelector("dt")).toBeNull();
    expect(within(panel).queryByText("Steps")).toBeNull();
  } finally {
    metadata.form.children![0].children = original;
  }
});
function mount(path = "/environments") {
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = makeRouter(history);
  const result = render(<App startData={startData} router={router} />);
  return { ...result, history, router, user: userEvent.setup() };
}
it("renders a keyboard-accessible list, sort and server filters without axe violations", async () => {
  const { container, user, history } = mount();
  await screen.findByRole("link", { name: "Environment 1" });
  const heading = screen.getByRole("columnheader", { name: /Environment/ });
  await user.click(heading);
  await waitFor(() =>
    expect(history.location.search).toContain("ordering=name"),
  );
  await user.click(screen.getByRole("button", { name: "Search options" }));
  const filter = await screen.findByRole("button", { name: "Production" });
  filter.focus();
  await user.keyboard("{Enter}{Escape}");
  await waitFor(() =>
    expect(history.location.search).toContain("filter=production"),
  );
  expect(
    (
      await axe.run(container, {
        rules: { "color-contrast": { enabled: false } },
      })
    ).violations,
  ).toEqual([]);
  screen.getByRole("link", { name: "Environment 1" }).focus();
  await user.keyboard("{Enter}");
  await screen.findByRole("heading", { name: "Environment 1", level: 1 });
  expect(history.location.state.pointer).toBe(false);
});
it("keeps denied actions focusable with reasons and follows cached records instantly", async () => {
  const { container, user, history } = mount();
  await user.click(await screen.findByRole("link", { name: "Environment 1" }));
  const button = await screen.findByRole("button", {
    name: "Approve",
  });
  expect(button.getAttribute("aria-disabled")).toBe("true");
  const reason = button.getAttribute("aria-describedby");
  expect(document.getElementById(reason!)?.textContent).toContain(
    "Only an administrator",
  );
  button.focus();
  await user.keyboard("{Enter}");
  await user.click(button);
  expect(button.hasAttribute("disabled")).toBe(false);
  const list = screen.getByRole("tablist");
  within(list).getByRole("tab", { name: "Steps" }).focus();
  await user.keyboard("{ArrowRight}");
  expect((document.activeElement as HTMLElement).textContent).toBe(
    "Technical details",
  );
  expect(history.location.hash).toBe("#tab=technical");
  expect(
    (
      await axe.run(container, {
        rules: { "color-contrast": { enabled: false } },
      })
    ).violations,
  ).toEqual([]);
  const nextRecord = screen.getByRole("button", { name: "Next record" });
  nextRecord.focus();
  await user.keyboard("{Enter}");
  await screen.findByRole("heading", { name: "Environment 2", level: 1 });
  expect(history.location.state.pointer).toBe(false);
  expect(screen.getByText("2 / 2")).toBeTruthy();
  expect(document.activeElement).toBe(nextRecord);
});
it("hides the record pager on a deep link and never draws absent technical data", async () => {
  const old = rows[0].result;
  delete (rows[0] as { result?: unknown }).result;
  try {
    mount("/environments/1");
    await screen.findByRole("heading", { name: "Environment 1", level: 1 });
    expect(screen.queryByRole("button", { name: "Next record" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Technical details" })).toBeNull();
  } finally {
    rows[0].result = old;
  }
});
it("keeps the source page in cache while a stale record refreshes on focus", async () => {
  const { user } = mount();
  await user.click(await screen.findByRole("link", { name: "Environment 1" }));
  await screen.findByRole("button", { name: "Approve" });
  const listCount = () =>
    requests.filter(
      (url) => new URL(url).pathname === "/api/v1/models/tenancy.environment/",
    ).length;
  const detailCount = () =>
    requests.filter(
      (url) => new URL(url).pathname === "/api/v1/models/tenancy.environment/1",
    ).length;
  const lists = listCount();
  const details = detailCount();
  const now = Date.now();
  const clock = vi.spyOn(Date, "now").mockReturnValue(now + 61_000);
  try {
    act(() => focusManager.setFocused(false));
    act(() => focusManager.setFocused(true));
    await waitFor(() => expect(detailCount()).toBeGreaterThan(details));
    expect(listCount()).toBe(lists);
  } finally {
    clock.mockRestore();
    focusManager.setFocused(undefined);
  }
});
it("registers every shared field shape once", () => {
  expect(fields.names().sort().join(" ")).toBe(
    "access capabilities environment_summary environment_type json kind label_list line_table module_description module_header mono number observed permission_chips person recent_operations reference status text time timeline",
  );
});

it.each([
  [1, "1 min ago"],
  [2, "2 min ago"],
  [60, "1 h ago"],
  [120, "2 h ago"],
  [1440, "1 day ago"],
  [2880, "2 days ago"],
])("uses singular and plural time units at %s minutes", (minutes, expected) => {
  render(
    <Time
      value={new Date(Date.now() - Number(minutes) * 60_000).toISOString()}
    />,
  );
  expect(screen.getByText(expected)).toBeTruthy();
});

it("omits the title field, repeated model heading and empty field/smart containers", async () => {
  const { container } = mount("/environments/1");
  const title = await screen.findByRole("heading", {
    name: "Environment 1",
    level: 1,
  });
  expect(title.closest('[class*="sheet"]')).toBeTruthy();
  expect(screen.queryByText("Name")).toBeNull();
  expect(
    screen.queryByRole("heading", { name: "Environment", level: 2 }),
  ).toBeNull();
  expect(container.querySelector('[class*="groups"]')).toBeNull();
  expect(container.querySelector('[aria-label="Related records"]')).toBeNull();
});

it("a guided flow numbers its steps, ticks the finished ones and marks the current one", () => {
  render(
    <ProgressTracker value="" stages={["Found", "Project", "Done"]} step={1} />,
  );
  const tracker = screen.getByRole("list", { name: "Progress" });
  expect(tracker.hasAttribute("data-steps")).toBe(true);
  const items = within(tracker).getAllByRole("listitem");
  expect(items[0].querySelector("svg")).toBeTruthy(); // finished: a tick
  expect(items[1].textContent).toContain("2"); // current: its number
  expect(items[2].textContent).toContain("3");
  expect(items[1].getAttribute("aria-current")).toBe("step");
});

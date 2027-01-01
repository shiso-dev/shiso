/** Restart, Start and Stop on a record: the window a button opens, what it sends, and where the
 * page says it stands afterwards. The server is stubbed at `fetch`. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { dismiss, getNotifications } from "../../lib/notifications";
import OperationDialog from "./OperationDialogs";
import { RecordPage } from "./RecordPage";

vi.mock("@tanstack/react-router", () => ({
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => (
    <a href={to}>{children}</a>
  ),
  useLocation: () => ({
    pathname: "/records/7",
    search: {},
    searchStr: "",
    href: "/records/7",
    hash: "",
    state: {},
  }),
  useNavigate: () => vi.fn(),
  useRouter: () => ({ history: { replace: vi.fn(), flush: vi.fn() } }),
}));
vi.mock("../PageFrame", () => ({
  useRecordFrameHost: (name: string) =>
    name === "actions" ? document.getElementById("gear-host") : null,
}));
vi.mock("../../lib/commands", async (original) => ({
  ...(await original<object>()),
  usePageCommands: () => undefined,
}));
vi.mock("../../lib/use-recent-record", () => ({
  useRecentRecord: () => undefined,
}));
vi.mock("../../lib/use-open-create", () => ({ useOpenCreate: () => vi.fn() }));
vi.mock("./CreateButton", () => ({ RecordNew: () => null }));

type Sent = {
  method: string;
  path: string;
  body: Record<string, unknown>;
  key: string | null;
};
type Reply = [number, unknown] | Promise<[number, unknown]>;

const facts = {
  request: false,
  services: [{ name: "odoo-acme.service", server: "web-1" }],
  production: false,
  code: false,
  answered_by: "",
  consequence: "The service is restarted now.",
};
const made = { id: "op-1", plan_revision: 1, state: "queued" };

let record: Record<string, unknown>;
let answer: Record<string, unknown>;
let operations: object[];
let sent: Sent[];
let replies: Record<string, () => Reply>;

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

async function server(input: RequestInfo | URL, init?: RequestInit) {
  const request = new Request(
    new URL(
      input instanceof Request ? input.url : String(input),
      window.location.origin,
    ),
    input instanceof Request ? input : init,
  );
  const path = new URL(request.url).pathname;
  const text = request.method === "GET" ? "" : await request.text();
  sent.push({
    method: request.method,
    path,
    body: text ? (JSON.parse(text) as Record<string, unknown>) : {},
    key: request.headers.get("Idempotency-Key"),
  });
  const ask = (verb: string, fallback: Reply) => replies[verb]?.() ?? fallback;
  if (request.method === "POST") {
    if (path.endsWith("/actions/approve"))
      return json(...(await ask("approve", [200, made])));
    if (path.endsWith("/operations.operation/"))
      return json(...(await ask("operation", [202, made])));
    return json(...(await ask("facts", [200, answer])));
  }
  if (path.includes("operations.operation"))
    return json(200, { count: operations.length, results: operations });
  if (path.endsWith("/7/") || path.endsWith("/7")) return json(200, record);
  return json(200, { count: 0, results: [] });
}

const button = (action: string, label: string, extra: object = {}) => ({
  key: action,
  type: "button",
  action,
  label,
  kind: "secondary",
  dialog: "service",
  ...extra,
});
const stop = { kind: "menu", destructive: true };
const metadata = {
  actions: [],
  form: {
    key: "form",
    type: "form",
    label: "Environment",
    title: "name",
    children: [
      {
        key: "header",
        type: "header",
        label: "",
        children: [
          button("restart", "Restart"),
          button("start", "Start"),
          button("stop", "Stop...", stop),
          button("request_restart", "Request restart"),
          button("request_start", "Request start"),
          button("request_stop", "Request stop...", stop),
          {
            key: "odoo_state",
            type: "field",
            field: "odoo_state",
            widget: "odoo_state",
            label: "Odoo",
          },
        ],
      },
    ],
  },
} as never;

const environments = {
  model: "tenancy.Environment",
  endpoint: "/api/v1/models/tenancy.environment/",
  route: "/environments",
  label: "Environments",
};
const resources = {
  model: "discovery.Resource",
  endpoint: "/api/v1/models/discovery.resource/",
  route: "/resources",
  label: "Resources",
};

const offered = (...verbs: string[]) =>
  Object.fromEntries(
    [
      "restart",
      "start",
      "stop",
      "request_restart",
      "request_start",
      "request_stop",
    ].map((verb) => [
      verb,
      verbs.includes(verb)
        ? { allowed: true }
        : { allowed: false, reason: "Offered elsewhere.", hidden: true },
    ]),
  );

beforeEach(() => {
  record = { id: 7, name: "A1-stg", actions: offered("restart", "stop") };
  answer = { ...facts };
  operations = [];
  sent = [];
  replies = {};
  vi.stubGlobal("fetch", vi.fn(server));
  document.body.appendChild(document.createElement("span")).id = "gear-host";
});
afterEach(() => {
  cleanup();
  getNotifications().items.forEach((item) => dismiss(item.id));
  document.getElementById("gear-host")?.remove();
  vi.unstubAllGlobals();
});

function mount(config = environments) {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <RecordPage config={config} id="7" metadata={metadata} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return userEvent.setup();
}
type User = ReturnType<typeof userEvent.setup>;

/** Press the header's button, or the gear's item, and wait for the window. */
async function open(user: User, name: string) {
  if (name.endsWith("...")) {
    await user.click(
      await screen.findByRole("button", { name: "Record actions" }),
    );
    await user.click(await screen.findByRole("menuitem", { name }));
  } else
    await user.click(
      await screen.findByRole("button", { name }, { timeout: 5000 }),
    );
  return screen.findByRole("dialog", {}, { timeout: 3000 });
}
/** The window once the server's facts are in it. */
async function ready(user: User, name: string) {
  const dialog = await open(user, name);
  await within(dialog).findByText(String(answer.consequence));
  return dialog;
}
const press = (user: User, dialog: HTMLElement, name: string) =>
  user.click(within(dialog).getByRole("button", { name }));
const posted = (end: string) =>
  sent.filter((call) => call.method === "POST" && call.path.endsWith(end));
const operationsPosted = () => posted("/operations.operation/");
const said = () => getNotifications().items.map((item) => item.message);
const closed = () =>
  waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

it.each([
  ["restart", "Restart", "Restart Odoo", "Restart", false],
  ["start", "Start", "Start Odoo", "Start", false],
  ["stop", "Stop...", "Stop Odoo", "Stop", false],
  [
    "request_restart",
    "Request restart",
    "Request restart",
    "Request restart",
    true,
  ],
  ["request_start", "Request start", "Request start", "Request start", true],
  ["request_stop", "Request stop...", "Request stop", "Request stop", true],
])(
  "the window of %s is named for the verb, and its button repeats it",
  async (verb, label, title, repeats, request) => {
    record.actions = offered(verb);
    answer = { ...facts, request };
    const user = mount();
    const dialog = await ready(user, label);
    expect(screen.getByRole("dialog", { name: title })).toBe(dialog);
    expect(within(dialog).getByRole("button", { name: repeats })).toBeTruthy();
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeTruthy();
    // the facts are asked for once, and nothing is made by opening
    expect(posted(`/7/actions/${verb}`)).toHaveLength(1);
    expect(operationsPosted()).toHaveLength(0);
  },
);

it("says which environment, that it is production, and each of two services with its server", async () => {
  record.name = "A1-prod";
  answer = {
    ...facts,
    production: true,
    services: [
      { name: "odoo-web.service", server: "web-1" },
      { name: "odoo-jobs.service", server: "web-2" },
    ],
    consequence: "The services are restarted now.",
  };
  const dialog = await ready(mount(), "Restart");
  expect(within(dialog).getByText("Environment")).toBeTruthy();
  expect(within(dialog).getByText("A1-prod")).toBeTruthy();
  expect(within(dialog).getByTitle("Production")).toBeTruthy();
  for (const words of [
    "odoo-web.service",
    "web-1",
    "odoo-jobs.service",
    "web-2",
  ])
    expect(dialog.textContent).toContain(words);
});

it("warns for a stop that it may start again with the server, and not for a restart", async () => {
  const user = mount();
  const restart = await ready(user, "Restart");
  expect(restart.textContent).not.toContain("may start again");
  await press(user, restart, "Cancel");
  await closed();
  // the server's sentence holds the whole of it, once
  answer = {
    ...facts,
    consequence: "Stopped. It may start again when the server restarts.",
  };
  const dialog = await ready(user, "Stop...");
  expect(dialog.textContent?.split("may start again")).toHaveLength(2);
  expect(
    within(dialog)
      .getByRole("button", { name: "Stop" })
      .getAttribute("data-kind"),
  ).toBe("danger");
});

it("has no field where it runs at once, sends the operation and says it started", async () => {
  const user = mount();
  const dialog = await ready(user, "Restart");
  expect(within(dialog).queryByRole("textbox")).toBeNull();
  await press(user, dialog, "Restart");
  await closed();
  expect(operationsPosted().map((call) => call.body)).toEqual([
    expect.objectContaining({
      action_type: "core.service.restart",
      action_version: 1,
      targets: [{ type: "environment", id: 7 }],
      arguments: {},
      as_request: false,
    }),
  ]);
  expect(posted("/actions/approve")).toHaveLength(0);
  expect(said()).toContain("Restart queued.");
});

it.each(["", "The client is on the phone."])(
  "asks for it with an optional reason (%j), says who can answer, and says it waits",
  async (reason) => {
    record.actions = offered("request_restart");
    answer = {
      ...facts,
      request: true,
      answered_by: "Waits for Ana Costa.",
      consequence:
        "The service is restarted once somebody else has approved it.",
    };
    const user = mount();
    const dialog = await ready(user, "Request restart");
    const field = within(dialog).getByRole("textbox", { name: "Reason" });
    expect(field.getAttribute("maxlength")).toBe("500");
    expect(field.hasAttribute("required")).toBe(false);
    expect(within(dialog).getByText("Waits for Ana Costa.")).toBeTruthy();
    expect(
      within(dialog).queryByRole("textbox", { name: /Two-step/ }),
    ).toBeNull();
    if (reason) await user.type(field, reason);
    await press(user, dialog, "Request restart");
    await closed();
    const [{ body }] = operationsPosted();
    expect(body.as_request).toBe(true);
    expect(body.reason ?? "").toBe(reason);
    expect(body.action_type).toBe("core.service.restart");
    expect(said()).toEqual([]);
  },
);

it("shows who can answer, without a reason field, to operations staff on production", async () => {
  answer = {
    ...facts,
    production: true,
    answered_by: "Waits for Ana Costa.",
    consequence: "The service is restarted once somebody else has approved it.",
  };
  const user = mount();
  const dialog = await ready(user, "Restart");
  expect(within(dialog).getByText("Waits for Ana Costa.")).toBeTruthy();
  expect(within(dialog).queryByRole("textbox")).toBeNull();
  await press(user, dialog, "Restart");
  await closed();
  expect(operationsPosted()[0].body.as_request).toBe(false);
  expect(said()).toEqual([]);
});

it("keeps the window with the server's words when the answer changed", async () => {
  replies.operation = () => [409, { detail: "You can do this yourself now." }];
  const user = mount();
  const dialog = await ready(user, "Restart");
  await press(user, dialog, "Restart");
  expect(
    await within(dialog).findByText("You can do this yourself now."),
  ).toBeTruthy();
  expect(screen.getByRole("dialog")).toBe(dialog);
  expect(said()).not.toContain("Restart queued.");
});

const approves = () => ({
  ...facts,
  production: true,
  code: true,
  consequence:
    "The service is restarted after you approve it with your two-step code.",
});

it("keeps a wrong code at the field and approves the same operation at the next try", async () => {
  answer = approves();
  let tries = 0;
  replies.approve = () =>
    ++tries === 1 ? [400, { code: ["That code is not right."] }] : [200, made];
  const user = mount();
  const dialog = await ready(user, "Restart");
  const field = within(dialog).getByRole("textbox", { name: /Two-step code/ });
  await user.type(field, "000000");
  await press(user, dialog, "Restart");
  expect(
    await within(dialog).findByText("That code is not right."),
  ).toBeTruthy();
  await user.clear(field);
  await user.type(field, "123456");
  await press(user, dialog, "Restart");
  await closed();
  expect(new Set(operationsPosted().map((call) => call.key)).size).toBe(1);
  expect(
    posted("/actions/approve").map((call) => [call.path, call.body]),
  ).toEqual(
    ["000000", "123456"].map((code) => [
      "/api/v1/models/operations.operation/op-1/actions/approve",
      { plan_revision: 1, code },
    ]),
  );
  expect(said()).toContain("Restart queued.");
});

it("cancels the operation when the window is closed after a wrong code", async () => {
  answer = approves();
  replies.approve = () => [400, { code: ["That code is not right."] }];
  const user = mount();
  const dialog = await ready(user, "Restart");
  await user.type(
    within(dialog).getByRole("textbox", { name: /Two-step code/ }),
    "000000",
  );
  await press(user, dialog, "Restart");
  await within(dialog).findByText("That code is not right.");
  await press(user, dialog, "Cancel");
  await closed();
  await waitFor(() => expect(posted("/op-1/actions/cancel")).toHaveLength(1));
  expect(said()).toEqual([]);
});

it("sends one operation for a second click", async () => {
  replies.operation = () => new Promise(() => {});
  const user = mount();
  const dialog = await ready(user, "Restart");
  const send = within(dialog).getByRole("button", { name: "Restart" });
  await user.click(send);
  await user.click(send);
  expect(operationsPosted()).toHaveLength(1);
});

it("has its rows while the facts are on their way", async () => {
  replies.facts = () => new Promise(() => {});
  const dialog = await open(mount(), "Restart");
  expect(within(dialog).getByText("Environment")).toBeTruthy();
  expect(within(dialog).getByText("Service")).toBeTruthy();
});

it("is done with the keyboard: focus on the button, Enter sends, focus back", async () => {
  const user = mount();
  const header = await screen.findByRole("button", { name: "Restart" });
  header.focus();
  await user.keyboard("{Enter}");
  const dialog = await screen.findByRole("dialog");
  await within(dialog).findByText(facts.consequence);
  await waitFor(() =>
    expect(document.activeElement).toBe(
      within(dialog).getByRole("button", { name: "Restart" }),
    ),
  );
  await user.keyboard("{Escape}");
  await closed();
  await waitFor(() => expect(document.activeElement).toBe(header));
  expect(operationsPosted()).toHaveLength(0);
  await user.keyboard("{Enter}");
  await screen.findByRole("dialog");
  await screen.findByText(facts.consequence);
  await user.keyboard("{Enter}");
  await closed();
  expect(operationsPosted()).toHaveLength(1);
});

it.each([
  [
    "the reason",
    { request: true },
    "request_restart",
    "Request restart",
    "textbox",
  ],
  ["the code", { code: true }, "restart", "Restart", "textbox"],
  ["Cancel for a stop", {}, "stop", "Stop...", "Cancel"],
])("starts at %s", async (_name, change, verb, label, at) => {
  record.actions = offered(verb);
  answer = { ...facts, ...change };
  const dialog = await ready(mount(), label);
  await waitFor(() =>
    expect(document.activeElement).toBe(
      at === "textbox"
        ? within(dialog).getByRole("textbox")
        : within(dialog).getByRole("button", { name: at }),
    ),
  );
});

it.each([
  [
    "systemd",
    { attributes: { unit: "odoo-a.service" } },
    { unit: "odoo-a.service" },
  ],
  ["docker", { status: { container: "odoo-a" } }, { container: "odoo-a" }],
])(
  "on the page of a %s service asks for that one service",
  async (flavor, more, args) => {
    record = {
      id: 7,
      name: "odoo-a",
      host: 3,
      flavor,
      actions: offered("restart"),
      ...more,
    };
    const user = mount(resources);
    const dialog = await ready(user, "Restart");
    await press(user, dialog, "Restart");
    await closed();
    expect(operationsPosted()[0].body).toMatchObject({
      action_type: "core.service.restart",
      targets: [{ type: "host", id: 3 }],
      arguments: args,
    });
  },
);

it.each([
  [
    "waiting_for_approval",
    "Waiting for approval",
    "Restart waits for approval",
  ],
  ["queued", "Queued", "Restart queued"],
])(
  "says on the page where a %s operation stands, with a link to it",
  async (state, status, words) => {
    record.odoo_state = {
      kind: "running",
      text: "Running",
      at: null,
      by: null,
      href: null,
    };
    operations = [
      { id: "op-1", action_type: "core.service.restart", state, status },
    ];
    mount();
    await screen.findByRole("button", { name: "Restart" });
    const line = await screen.findByText((_, element) =>
      Boolean(
        element &&
        element.textContent === words &&
        ![...element.children].some((child) => child.textContent === words),
      ),
    );
    const link =
      line.closest("a") ??
      line.querySelector("a") ??
      line.parentElement!.querySelector("a");
    expect(link?.getAttribute("href")).toBe("/operations/op-1");
  },
);

it("shows why somebody asked, above the code they approve with", async () => {
  const services = createServices(startData);
  const operation = {
    id: "op-1",
    title: "Restart Odoo on A1-prod",
    plan_revision: 1,
    needs_code: true,
    reason: "The client is on the phone.",
    targets: [{ type: "environment", id: 7, name: "A1-prod" }],
  };
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <OperationDialog verb="approve" record={operation} close={() => {}} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const dialog = await screen.findByRole("dialog");
  const reason = within(dialog).getByText("The client is on the phone.");
  expect(within(dialog).getByText("Reason")).toBeTruthy();
  expect(
    reason.compareDocumentPosition(within(dialog).getByRole("textbox")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

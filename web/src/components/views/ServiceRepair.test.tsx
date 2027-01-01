/** What the first user of Restart, Start and Stop found. */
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
            key: "assign_again",
            type: "button",
            action: "assign_again",
            label: "Assign again",
            confirm: "Assign again confirms it.",
            confirm_fields: "environment_link",
          },
          {
            key: "environment_link",
            type: "field",
            field: "environment_link",
            widget: "reference",
            label: "Environment",
          },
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

function mount() {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <RecordPage config={environments} id="7" metadata={metadata} />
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
const said = () => getNotifications().items.map((item) => item.message);
const closed = () =>
  waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

const path = (end: string) => posted(end).map((call) => call.path);
const line = async (words: string) =>
  screen.findByText(
    (_, element) =>
      element?.getAttribute("role") === "status" &&
      element.textContent === words,
  );

it("shows the client, the server's sentence once, and what each service does", async () => {
  answer = {
    ...facts,
    client: "Acme",
    consequence:
      "Nobody can work in this Odoo. It may start again when the server restarts.",
    services: [
      { name: "odoo-web.service", state: "running" },
      { name: "odoo-jobs.service", state: "stopped, will be started" },
    ],
  };
  const dialog = await ready(mount(), "Stop...");
  expect(within(dialog).getByText("Client")).toBeTruthy();
  expect(within(dialog).getByText("Acme")).toBeTruthy();
  expect(dialog.textContent).toContain("stopped, will be started");
  expect(dialog.textContent?.split("may start again")).toHaveLength(2);
});

it("says queued after the click, and nothing where the window only asks", async () => {
  const user = mount();
  await press(user, await ready(user, "Restart"), "Restart");
  await closed();
  expect(said()).toEqual(["Restart queued."]);
});

it("cancels the operation it made when closed after a wrong code", async () => {
  answer = { ...facts, production: true, code: true };
  replies.approve = () => [400, { code: ["That code is not right."] }];
  const user = mount();
  const dialog = await ready(user, "Restart");
  await user.type(
    within(dialog).getByRole("textbox", { name: /Two-step code/ }),
    "000000",
  );
  await press(user, dialog, "Restart");
  await within(dialog).findByText("That code is not right.");
  expect(within(dialog).queryByText(/Approving this/)).toBeNull();
  await press(user, dialog, "Cancel");
  await closed();
  await waitFor(() => expect(path("/op-1/actions/cancel")).toHaveLength(1));
  expect(posted("/op-1/actions/cancel")[0].body).toEqual({
    reason: "Closed without a valid code.",
  });
  expect(said()).toEqual([]);
});

it.each([
  ["waiting_for_approval", "restart", "Restart waits for approval"],
  ["queued", "stop", "Stop queued"],
  ["running", "stop", "Stopping since 14:02"],
])("says %s of a %s in one line", async (state, verb, words) => {
  operations = [
    {
      id: "op-1",
      action_type: `core.service.${verb}`,
      state,
      updated_at: new Date(2027, 0, 1, 14, 2).toISOString(),
    },
  ];
  record.odoo_state = {
    kind: "running",
    text: "Running",
    at: null,
    by: null,
    href: null,
  };
  mount();
  await line(words);
});

it("shows the state of the Odoo while nothing is under way", async () => {
  record.odoo_state = {
    kind: "failed",
    text: "Restart failed",
    at: null,
    by: null,
    href: "/operations/op-9",
  };
  mount();
  const found = await line("Restart failed");
  expect(found.querySelector("a")?.getAttribute("href")).toBe(
    "/operations/op-9",
  );
});

it("names the environment that Assign again confirms", async () => {
  record.actions = { assign_again: { allowed: true } };
  record.environment_link = [{ type: "environment", id: 7, name: "A1-prod" }];
  const user = mount();
  await user.click(await screen.findByRole("button", { name: "Assign again" }));
  const dialog = await screen.findByRole("dialog", {}, { timeout: 3000 });
  expect(within(dialog).getByText("A1-prod")).toBeTruthy();
});

it("has no line for an environment without an Odoo", async () => {
  record.odoo_state = null;
  mount();
  await screen.findByRole("button", { name: "Restart" });
  expect(screen.queryByRole("status", { name: "" })).toBeNull();
  expect(sent.filter((call) => call.path.includes("operation"))).toEqual([]);
});

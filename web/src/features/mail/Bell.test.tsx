/** The bell: its number, its menu by keyboard, "Mark all read", and what the chatter marks. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { registry } from "../../lib/registry";
import { appsOf } from "../../lib/navigation";
import { Bell } from "./Bell";
import Chatter from "./Chatter";
import MarkRead from "./MarkRead";
import "./register";

let client: QueryClient;
let pathname = "/";
const navigate = vi.fn();
vi.mock("../../lib/services", () => ({
  useServices: () => ({ queryClient: client, startData: { csrf_token: "t" } }),
}));
vi.mock("@tanstack/react-router", () => ({
  useRouter: () => undefined,
  useLocation: () => ({ pathname: "/", hash: "", state: {} }),
  useNavigate: () => navigate,
}));
vi.mock("../../lib/use-page-location", () => ({
  usePageLocation: () => ({ pathname, searchStr: "", state: {} }),
}));

const row = (id: number, state = "unread", over = {}) => ({
  id,
  state,
  record: `Record ${id}`,
  record_context: "",
  record_type: "Server",
  href: `/hosts/${id}`,
  author: "Sara",
  text: `text ${id}`,
  created_at: new Date().toISOString(),
  ...over,
});
let rows: ReturnType<typeof row>[];
let sent: { path: string; body: unknown; background: boolean }[];
let more: number;
let held: Promise<void> | undefined; // a post is answered only after this
let down: string; // the filter whose list cannot be read

async function server(input: URL | string, init: RequestInit = {}) {
  const url = new URL(String(input), window.location.origin);
  if (init.method === "POST") {
    const headers = init.headers as Record<string, string>;
    sent.push({
      path: url.pathname,
      body: JSON.parse(String(init.body)),
      background: headers["X-SHISO-Background"] === "1",
    });
    await held;
    rows = rows.map((each) => ({ ...each, state: "read" }));
    more = 0;
    return new Response(JSON.stringify({ read: 1 }));
  }
  if (url.pathname.includes("/threads/"))
    return new Response(
      JSON.stringify({
        count: 0, next: null, previous: null, results: [], unread_up_to: 7,
      }),
    ); // prettier-ignore
  if (down === url.searchParams.get("filter"))
    return new Response("{}", { status: 500 });
  const found = rows.filter(
    (each) => each.state === url.searchParams.get("filter"),
  );
  const count = found.length + (found.length ? more : 0);
  return new Response(JSON.stringify({ count, next: null, results: found }));
}

const draw = (node: React.ReactNode) => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>{node}</QueryClientProvider>,
  );
};
beforeEach(() => {
  rows = [];
  sent = [];
  more = 0;
  down = "";
  held = undefined;
  navigate.mockClear();
  vi.stubGlobal("fetch", vi.fn(server));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
const READ = "/api/v1/models/mail.notification/actions/read";

it("says the number in words, and shows no badge at zero", async () => {
  draw(<Bell href="/inbox" />);
  const none = await screen.findByRole("button", { name: "Inbox" });
  expect(none.textContent).toBe("");
  cleanup();
  rows = [row(1)];
  more = 149;
  draw(<Bell href="/inbox" />);
  const many = await screen.findByRole("button", { name: "Inbox, 150 unread" });
  expect(many.textContent).toBe("99+");
});

it("opens by keyboard: unread ones under a heading, then read ones", async () => {
  rows = [row(3), row(2, "read"), row(1, "read")];
  draw(<Bell href="/inbox" />);
  await screen.findByRole("button", { name: "Inbox, 1 unread" });
  await userEvent.tab();
  await userEvent.keyboard("{Enter}");
  await screen.findByRole("menuitem", { name: "Record 1" });
  expect(
    screen.getAllByRole("menuitem").map((item) => item.textContent),
  ).toEqual([
    "Record 3Server · Just now · Sara: text 3",
    "Record 2Server · Just now · Sara: text 2",
    "Record 1Server · Just now · Sara: text 1",
    "Mark all read",
    "View all",
  ]);
  expect(
    screen.getAllByRole("group").map((group) => group.firstChild?.textContent),
  ).toEqual(["Unread", "Read"]);
});

it("marks the notice about one's own account once it is opened", async () => {
  // no kind of record: only the person's own account has none
  rows = [
    row(5, "unread", {
      record: "Your account",
      record_type: "",
      href: "/preferences",
    }),
  ];
  draw(<Bell href="/inbox" />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Inbox, 1 unread" }),
  );
  const notice = await screen.findByRole("menuitem", { name: "Your account" });
  expect(notice.textContent).toBe("Your accountJust now · Sara: text 5");
  await userEvent.click(notice);
  await waitFor(() =>
    expect(sent).toEqual([
      { path: READ, body: { ids: [5] }, background: true },
    ]),
  );
  expect(navigate).toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  await screen.findByRole("button", { name: "Inbox" });
});

it("marks all read up to the newest one shown, and the number goes", async () => {
  rows = [row(9), row(4)];
  draw(<Bell href="/inbox" />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Inbox, 2 unread" }),
  );
  await userEvent.click(
    await screen.findByRole("menuitem", { name: "Mark all read" }),
  );
  await screen.findByRole("button", { name: "Inbox" });
  expect(sent).toEqual([{ path: READ, body: { up_to: 9 }, background: false }]);
});

it("tells two environments of one name apart by their project", async () => {
  rows = [
    row(2, "unread", { record: "Production", record_context: "Shop" }),
    row(1, "unread", { record: "Production", record_context: "ERP" }),
  ];
  draw(<Bell href="/inbox" />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Inbox, 2 unread" }),
  );
  await screen.findByRole("menuitem", { name: "Shop / Production" });
  expect(
    screen.getByRole("menuitem", { name: "ERP / Production" }),
  ).toBeTruthy();
});

it("shows what was just marked under Read when opened again by keyboard", async () => {
  rows = [row(9)];
  let answer = () => {};
  held = new Promise((resolve) => (answer = resolve));
  draw(<Bell href="/inbox" />);
  const bell = await screen.findByRole("button", { name: /^Inbox/ });
  await screen.findByRole("button", { name: "Inbox, 1 unread" });
  await userEvent.tab();
  await userEvent.keyboard("{Enter}");
  const focused = (name: string) =>
    waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("menuitem", { name }),
      ),
    );
  await focused("Record 9");
  await userEvent.keyboard("{ArrowDown}");
  await focused("Mark all read");
  await userEvent.keyboard("{Enter}");
  await waitFor(() => expect(document.activeElement).toBe(bell));
  answer();
  await screen.findByRole("button", { name: "Inbox" });
  await userEvent.keyboard("{Enter}");
  await screen.findByRole("menuitem", { name: "Record 9" });
  expect(screen.getByRole("group", { name: "Read" })).toBeTruthy();
});

it.each(["read", "unread"])(
  "says so when the %s ones cannot be loaded",
  async (filter) => {
    down = filter;
    draw(<Bell href="/inbox" />);
    await userEvent.click(await screen.findByRole("button", { name: "Inbox" }));
    await screen.findByRole("menuitem", {
      name: "Notifications could not be loaded.",
    });
    expect(screen.getByRole("menuitem", { name: "View all" })).toBeTruthy();
  },
);

it("says on the inbox that you are there", async () => {
  draw(<Bell href="/inbox" />);
  const away = await screen.findByRole("button", { name: "Inbox" });
  expect(away.getAttribute("aria-current")).toBeNull();
  cleanup();
  pathname = "/inbox";
  draw(<Bell href="/inbox" />);
  const here = await screen.findByRole("button", { name: "Inbox" });
  pathname = "/";
  expect(here.getAttribute("aria-current")).toBe("page");
});

it("says so when there is nothing", async () => {
  draw(<Bell href="/inbox" />);
  await userEvent.click(await screen.findByRole("button", { name: "Inbox" }));
  await screen.findByRole("menuitem", { name: "No notifications yet." });
  expect(screen.queryByRole("menuitem", { name: "Mark all read" })).toBeNull();
  expect(screen.getByRole("menuitem", { name: "View all" })).toBeTruthy();
});

it("cuts a long text, so the last line of the menu stays in sight", async () => {
  rows = [row(1, "unread", { text: "long ".repeat(60) })];
  draw(<Bell href="/inbox" />);
  await userEvent.click(await screen.findByRole("button", { name: /inbox/i }));
  const line = await screen.findByRole("menuitem", { name: /record 1/i });
  expect(line.textContent).toMatch(/long…$/);
  expect(line.textContent!.length).toBeLessThan(140);
});

it("draws text as text", async () => {
  rows = [row(1, "unread", { text: "<img src=x>", record: "<b>x</b>" })];
  draw(<Bell href="/inbox" />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Inbox, 1 unread" }),
  );
  const item = await screen.findByRole("menuitem", { name: "<b>x</b>" });
  expect(item.querySelectorAll("img, b")).toHaveLength(0);
});

it("the chatter marks what its record told, once, and not as the person's own act", async () => {
  draw(
    <Chatter
      node={{ type: "chatter", key: "chatter", label: "" }}
      model="tenancy.Client"
      record={{ id: 5 }}
    />,
  );
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent).toEqual([
    {
      path: READ,
      body: { up_to: 7, model: "tenancy.client", record_id: "5" },
      background: true,
    },
  ]);
});

it("marks the ticked rows at once", async () => {
  const done = vi.fn();
  draw(<MarkRead rows={[row(1), row(2)]} close={vi.fn()} done={done} />);
  await waitFor(() => expect(done).toHaveBeenCalledOnce());
  expect(sent).toEqual([
    { path: READ, body: { ids: [1, 2] }, background: false },
  ]);
});

it("is drawn under its menu's key, which is then no app", () => {
  expect(registry.category("systray").get("mail.menu_inbox")).toBe(Bell);
  expect(appsOf([{ key: "mail.menu_inbox" }, { key: "fleet" }])).toEqual([
    { key: "fleet" },
  ]);
});

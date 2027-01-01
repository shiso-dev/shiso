// Decision 0175, amended: loading, errors and empty pages say what is true.
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { focusManager } from "@tanstack/react-query";
import { App } from "./App";
import { makeRouter } from "./router";
import { startData, warmViews } from "./test-data";
import {
  NetworkError,
  probe,
  reportOnline,
  useOffline,
} from "./api/connection";
import { isMissingCode, later } from "./lib/error-routing";
import { createServices, ServicesContext } from "./lib/services";
import { QueryClientProvider } from "@tanstack/react-query";
import TwoStep, { browsersQuery } from "./components/actions/TwoStep";
import { RequestState } from "./components/views/RequestState";
import { ApiError } from "./api/client";
import { ErrorNotice } from "./components/views/ErrorNotice";
import type { ViewMetadata } from "./lib/view-types";

const metadata: ViewMetadata = {
  create: { allowed: false, reason: "No." },
  hash: "load-states",
  actions: [],
  view_mode: ["list", "card", "form"],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Environments",
    children: [
      { type: "field", key: "name", field: "name", label: "Environment" },
    ],
  },
  card: {
    title: "name",
    secondary: "name",
    statuses: "name",
    count: "name",
    count_label: "items",
  },
  form: {
    type: "form",
    key: "form",
    label: "Environment",
    title: "name",
    children: [
      {
        type: "group",
        key: "details",
        label: "Environment",
        children: [
          { type: "field", key: "name", field: "name", label: "Name" },
        ],
      },
    ],
  },
};
const rows = [1, 2].map((id) => ({
  id,
  name: `Environment ${id}`,
  actions: {},
}));
const item = {
  kind: "open_incident",
  id: "9",
  label: "Service down on A1",
  status: "Open incident",
  tone: "danger",
  icon: "triangle-alert",
  raised_at: "2026-12-20T10:00:00Z",
  route: "/incidents/9",
};

type Kind =
  "views" | "columns" | "choice" | "list" | "record" | "attention" | "other";
type Answer = "ok" | 403 | 500 | "offline" | "hang" | Promise<unknown>;
// The top bar's count and a client page's permission check are not the page's own read.
const kindOf = ({ pathname: path, search }: URL): Kind =>
  path.includes("/client-actions/") || search === "?page_size=1&mine=true"
    ? "other"
    : path.includes("/view-preferences/")
      ? "columns"
      : path.includes("/interface-preferences")
        ? "choice"
        : path.includes("/views/")
          ? "views"
          : /tenancy\.environment\/\d+$/.test(path)
            ? "record"
            : /tenancy\.environment\/?$/.test(path)
              ? "list"
              : path.endsWith("/attention")
                ? "attention"
                : "other";

let answer: (kind: Kind, url: URL) => Answer = () => "ok";
let asked: { kind: Kind; search: string }[] = [];
let noItems = false;
// the whole server is away, its health page too
let serverAway = false;
const count = (kind: Kind) => asked.filter((a) => a.kind === kind).length;
const gate = () => {
  let open!: () => void;
  const promise = new Promise<void>((resolve) => (open = resolve));
  return { promise, open };
};
const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });

beforeAll(warmViews, 60_000);
beforeEach(() => {
  reportOnline();
  answer = () => "ok";
  asked = [];
  noItems = false;
  serverAway = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL | string | Request) => {
      const url = new URL(
        input instanceof Request ? input.url : input.toString(),
        window.location.origin,
      );
      if (serverAway) throw new TypeError("Failed to fetch");
      if (url.pathname === "/healthz") return json({});
      const kind = kindOf(url);
      asked.push({ kind, search: url.search });
      const how = answer(kind, url);
      if (how === "offline") throw new TypeError("Failed to fetch");
      if (how === "hang") await new Promise(() => {});
      else if (typeof how === "object") await how;
      else if (how !== "ok")
        return json(how === 500 ? { error_id: "7F3A-91C2" } : {}, how);
      if (kind === "columns") return json({ columns: ["name"] });
      if (kind === "choice") return json({ action_views: {} });
      if (kind === "views") return json(metadata);
      if (kind === "record")
        return json(rows[Number(url.pathname.split("/").at(-1)) - 1]);
      if (url.pathname.includes("/client-actions/"))
        return json({ type: "client", tag: "attention", parameters: {} });
      if (kind === "attention")
        return json({
          count: noItems ? 0 : 1,
          next: null,
          previous: null,
          results: noItems ? [] : [item],
        });
      if (url.searchParams.has("group_by") && !url.searchParams.has("name"))
        return json({
          groups: [{ value: "a", label: "Group A", count: 2 }],
          count: 1,
          has_more: false,
        });
      return json({ count: 2, next: null, previous: null, results: rows });
    }),
  );
  vi.useFakeTimers({
    toFake: [
      "setTimeout",
      "clearTimeout",
      "setInterval",
      "clearInterval",
      "Date",
    ],
  });
});
afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const realSetTimeout = globalThis.setTimeout;
const tick = async (ms = 50) => {
  await act(() => vi.advanceTimersByTimeAsync(ms));
  await act(() => new Promise<void>((done) => realSetTimeout(done, 15)));
};
async function until(done: () => boolean, what = "the page") {
  for (let i = 0; i < 200 && !done(); i++) await tick(50);
  expect(done(), `${what}: ${document.body.textContent}`).toBe(true);
}
/** Past the one retry of a failed read, which waits a second. */
const settle = async () => {
  for (let i = 0; i < 20; i++) await tick(150);
};
const mount = (path: string) => {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  render(<App startData={startData} router={router} />);
  return router;
};
const text = () => document.querySelector("main")?.textContent ?? "";
const badge = () =>
  screen
    .queryAllByRole("status")
    .find((e) => /Loading…/.test(e.textContent ?? "")) ?? null;
const failed = () => text().includes("This did not load");
const emptyText =
  /No [^.]*(yet|match these filters)\.|Nothing matches this search\./;
const retryButtons = () =>
  screen.queryAllByRole("button", { name: "Try again" });
const times = (part: string) => text().split(part).length - 1;
const rowsShown = () => Boolean(screen.queryByText("Environment 2"));
const itemShown = () => Boolean(screen.queryByText(item.label));
/** The window comes back after the data went stale: what is on screen is read again. */
const comeBack = async () => {
  await tick(120_000);
  act(() => focusManager.setFocused(false));
  act(() => focusManager.setFocused(true));
};

// F1 and F4
it.each([
  "/environments",
  "/environments?view=card",
  "/environments?search=x",
  "/environments?group_by=name",
])("a failed list says it failed, never that it is empty: %s", async (path) => {
  answer = (kind) => (kind === "list" ? 500 : "ok");
  mount(path);
  await until(failed, "the message");
  await settle();
  expect(text()).not.toMatch(emptyText);
  expect(text()).not.toContain("Loading");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
});

it("a list without a connection says nothing it does not know, and opens by itself", async () => {
  let offline = true;
  answer = (kind) => (offline && kind === "list" ? "offline" : "ok");
  mount("/environments");
  await until(() => text().includes("Nothing to show yet"), "the message");
  await settle();
  expect(text()).toContain("It opens by itself when the connection is back.");
  expect(text()).not.toMatch(emptyText);
  expect(text()).not.toContain("Loading");
  // F8: no data is shown, so the bar says when the server last answered.
  expect(screen.getByRole("alert").textContent).toContain(
    "It last answered at",
  );
  expect(document.body.textContent).not.toContain("The data shown");
  offline = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry now" }));
  await until(rowsShown, "the rows after the connection is back");
});

it("has no pager and no Loading words while a list loads", async () => {
  answer = (kind) => (kind === "list" ? "hang" : "ok");
  mount("/environments");
  await until(() => badge() !== null, "the badge");
  expect(text()).not.toContain("Loading");
  expect(screen.queryByRole("group", { name: "List pages" })).toBeNull();
});

// F3: one failure asks twice (the read and its one retry), and no frame is empty.
function watch(old: () => boolean) {
  let empty = 0;
  const observer = new MutationObserver(() => {
    if (!old() && !failed()) empty++;
  });
  observer.observe(document.body, {
    childList: true,
    subtree: true,
    characterData: true,
  });
  return () => {
    observer.disconnect();
    return empty;
  };
}

it.each([
  ["Attention", "attention", "/attention"],
  ["a list", "list", "/environments"],
  ["a record", "record", "/environments/1"],
] as const)("a first load of %s that fails asks twice", async (_, kind, to) => {
  answer = (k) => (k === kind ? 500 : "ok");
  mount(to);
  await until(failed, "the message");
  await settle();
  expect(count(kind)).toBe(2);
});

it.each([
  ["a record", "record", "/environments/1", {}],
  ["a failed search", "list", "/environments", { search: "x" }],
  ["Attention", "attention", "/attention", {}],
] as const)(
  "going to %s that fails: the old page, then the message, two requests",
  async (_, kind, to, search) => {
    const router = mount("/environments");
    await until(rowsShown);
    answer = (k) => (k === kind ? 500 : "ok");
    asked = [];
    const emptyFrames = watch(rowsShown);
    void router.navigate({ to, search });
    await until(failed, "the message");
    await settle();
    expect(emptyFrames()).toBe(0);
    expect(count(kind)).toBe(2);
  },
);

// F5 and F7
it("keeps the message while it asks again, with a busy button and no badge", async () => {
  answer = (kind) => (kind === "record" ? 500 : "ok");
  mount("/environments/1");
  await until(failed);
  await settle();
  const held = gate();
  answer = (kind) => (kind === "record" ? held.promise : "ok");
  fireEvent.click(retryButtons()[0]);
  await tick(600);
  expect(failed()).toBe(true);
  expect(retryButtons()[0].getAttribute("data-loading")).toBe("true");
  expect(badge()).toBeNull();
  held.open();
  await until(() => Boolean(screen.queryByRole("heading", { level: 1 })));
});

it("keeps Attention's message when the minute poll asks again", async () => {
  answer = (kind) => (kind === "attention" ? 500 : "ok");
  mount("/attention");
  await until(failed);
  await settle();
  answer = (kind) => (kind === "attention" ? "hang" : "ok");
  const before = count("attention");
  await tick(61_000);
  expect(count("attention")).toBeGreaterThan(before);
  expect(failed()).toBe(true);
  expect(badge()).toBeNull();
});

it.each(["/environments/1", "/environments", "/attention"])(
  "says each sentence once when nothing loaded: %s",
  async (path) => {
    answer = (kind) =>
      ["record", "list", "attention"].includes(kind) ? 500 : "ok";
    mount(path);
    await until(failed);
    await settle();
    expect(times("This did not load")).toBe(1);
    expect(times("The server had a problem.")).toBe(1);
    expect(times("The error ID is 7F3A-91C2.")).toBe(1);
    expect(text()).not.toContain("Could not load this page");
    expect(retryButtons()).toHaveLength(1);
  },
);

it("offers no Try again for a refused tab", () => {
  render(<ErrorNotice error={new ApiError(403)} retry={() => {}} />);
  expect(retryButtons()).toHaveLength(0);
});

// F6
it("draws no empty white card while a list loads", async () => {
  answer = (kind) => (kind === "list" ? "hang" : "ok");
  mount("/environments");
  await until(() => badge() !== null, "the badge");
  expect(document.querySelector('[class*="firstCard"]')).toBeNull();
});

it("takes the search shape away after a refusal", async () => {
  answer = (_, url) => (url.pathname.includes("/client-actions/") ? 403 : "ok");
  mount("/attention");
  await until(() => text().includes("You are not allowed"));
  await settle();
  expect(document.querySelector("[data-ghost]")).toBeNull();
  expect(retryButtons()).toHaveLength(0);
});

// F9
it.each([
  ["a list", "list", "/environments", rowsShown],
  ["Attention", "attention", "/attention", itemShown],
] as const)(
  "keeps the rows of %s and says that the refresh failed",
  async (_, kind, path, shown) => {
    mount(path);
    await until(shown);
    await tick(40_000); // old enough to be read again, before the next timed read
    answer = (k) => (k === kind ? 500 : "ok");
    const said = () =>
      text().includes("Could not refresh. Your last data is still shown.");
    act(() => focusManager.setFocused(false));
    act(() => focusManager.setFocused(true));
    await settle();
    expect(said()).toBe(false); // one failure nobody asked for is not said
    await comeBack();
    await until(said, "the sentence");
    expect(shown()).toBe(true);
    expect(failed()).toBe(false);
  },
);

// F10
it("holds the old page until Attention's own search is read", async () => {
  const router = mount("/environments");
  await until(rowsShown);
  const held = gate();
  answer = (kind, url) =>
    kind === "attention" && url.searchParams.has("search")
      ? held.promise
      : "ok";
  void router.navigate({ to: "/attention", search: { search: "down" } });
  await tick(600);
  expect(rowsShown()).toBe(true);
  held.open();
  await until(itemShown);
});

it("shows no rows and no pager before the saved view choice is read", async () => {
  const held = gate();
  answer = (kind) => (kind === "choice" ? held.promise : "ok");
  mount("/environments");
  await until(() => badge() !== null, "the badge");
  await tick(600);
  expect(screen.queryByRole("group", { name: "List pages" })).toBeNull();
  held.open();
  await until(rowsShown);
});

it("says that nothing needs attention when the list is empty", async () => {
  noItems = true;
  mount("/attention");
  await until(
    () => text().includes("Nothing needs attention."),
    "the sentence",
  );
});

// F2
it("Try again on the slow badge asks the server again", async () => {
  answer = (kind) => (kind === "attention" ? "hang" : "ok");
  mount("/attention");
  await until(() => badge() !== null, "the badge");
  await tick(10_000);
  answer = () => "ok";
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await until(itemShown, "the rows");
  expect(count("attention")).toBe(2);
});

it.each([
  ["a search", "list", { search: "x" }, {}],
  ["a record", "record", "/environments/1", "/environments/2"],
] as const)(
  "asks again when a person goes back to %s that had failed",
  async (_, kind, bad, other) => {
    const go = (to: string | object) =>
      void router.navigate(
        typeof to === "string" ? { to } : { to: "/environments", search: to },
      );
    const router = mount("/environments");
    await until(rowsShown);
    answer = (k) => (k === kind ? 500 : "ok");
    go(bad);
    await until(failed, "the message");
    await settle();
    answer = () => "ok";
    go(kind === "list" ? {} : other);
    await until(() => !failed(), "the other page");
    await settle();
    asked = [];
    go(bad);
    await settle();
    expect(count(kind)).toBeGreaterThan(0);
    expect(failed()).toBe(false);
  },
);

it("keeps Attention's message, not old rows, when a failed search is asked again", async () => {
  const router = mount("/attention");
  await until(itemShown);
  answer = (kind) => (kind === "attention" ? 500 : "ok");
  void router.navigate({ to: "/attention", search: { search: "x" } });
  await until(failed, "the message");
  await settle();
  answer = (kind) => (kind === "attention" ? "hang" : "ok");
  fireEvent.click(retryButtons()[0]);
  await tick(600);
  expect(failed()).toBe(true);
  expect(itemShown()).toBe(false);
});

it("asks again when the menu entry of a failed list is clicked", async () => {
  answer = (kind) => (kind === "list" ? 500 : "ok");
  mount("/environments");
  await until(failed, "the message");
  await settle();
  answer = () => "ok";
  fireEvent.click(screen.getByRole("link", { name: "Environments" }));
  await until(rowsShown, "the rows");
});

// Repair 1, point 0: the loader's own reads failed, so no screen was waiting on them.
it.each([
  ["a list", "/environments", rowsShown],
  [
    "a grouped list",
    "/environments?group_by=name",
    () => text().includes("Group A"),
  ],
  [
    "a record",
    "/environments/1",
    () =>
      Boolean(
        screen.queryByRole("heading", { level: 1, name: "Environment 1" }),
      ),
  ],
  [
    "cards",
    "/environments?view=card",
    () => screen.queryAllByText("Environment 2").length > 0,
  ],
  ["Attention", "/attention", () => itemShown()],
])(
  "opens %s by itself after the whole server was away",
  async (_, path, there) => {
    const fromList = path === "/attention";
    const router = mount(fromList ? "/environments" : "/attention");
    await until(fromList ? rowsShown : itemShown);
    serverAway = true;
    void router.navigate({ href: path });
    await until(() => text().includes("Nothing to show yet"), "the message");
    await settle();
    serverAway = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry now" }));
    await settle();
    await until(there, "the page after the connection is back");
    expect(text()).not.toContain("Nothing to show yet");
  },
);

// Points 1 and 3: one rule for both messages.
const busy = (name = "Try again") =>
  screen.getByRole("button", { name }).getAttribute("data-loading") === "true";

it.each([
  ["ErrorNotice", ErrorNotice],
  ["RequestState", RequestState],
])("%s shows that it asks until the answer is in", async (_, Message) => {
  const held = gate();
  render(<Message error={new ApiError(500)} retry={() => held.promise} />);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await tick();
  expect(busy()).toBe(true);
  held.open();
  await tick();
  expect(busy()).toBe(false);
});

it("draws the message of a read that is asked again by a screen drawn anew", () => {
  render(
    <ErrorNotice error={null} asking retry={() => {}}>
      Could not load the repositories.
    </ErrorNotice>,
  );
  expect(screen.getByRole("alert").textContent).toContain(
    "Could not load the repositories.",
  );
  expect(busy()).toBe(true);
  cleanup();
  render(<RequestState error={null} asking retry={() => {}} />);
  expect(screen.getByRole("alert").textContent).toContain("This did not load");
  expect(busy()).toBe(true);
});

// Point 2, and the icon that does not mean help.
it("never calls a part a page, and marks no connection with the warning sign", () => {
  expect(new ApiError(502).message).not.toContain("page");
  render(<RequestState error={new NetworkError()} retry={() => {}} />);
  expect(document.querySelector("svg")?.getAttribute("class")).toContain(
    "triangle-alert",
  );
});

// No network: the page's own code could not be fetched.
it("takes missing page code for a lost connection, not for a crash", () => {
  for (const message of [
    "Failed to fetch dynamically imported module: http://x/assets/a.js",
    "error loading dynamically imported module",
    "Importing a module script failed.",
    "Unable to preload CSS for /assets/a.css",
  ])
    expect(isMissingCode(new TypeError(message))).toBe(true);
  expect(isMissingCode(new TypeError("x is undefined"))).toBe(false);
});

// Repair 2, A: a part that is drawn inside a page.
const noCode = () =>
  new TypeError("Failed to fetch dynamically imported module: http://x/a.js");

it("a part already in is passed on as it is, so no empty frame is drawn for it", () => {
  const arrived = { then: (done: (module: string) => void) => done("part") };
  expect(later(() => arrived as Promise<string>)()).toBe(arrived);
});

it("a part whose code did not arrive waits for the connection and asks again", async () => {
  const bar = renderHook(useOffline);
  let tries = 0;
  let got: string | undefined;
  serverAway = true;
  void later(async () => {
    if (++tries === 1) throw noCode();
    return "code";
  })().then((code) => (got = code));
  await tick();
  expect(got).toBeUndefined();
  expect(bar.result.current).toBe(true);
  serverAway = false;
  await act(probe);
  await tick();
  expect(got).toBe("code");
  expect(tries).toBe(2);
});

it("asks once more when the server is back by the time it is asked", async () => {
  let tries = 0;
  const load = later(async () => {
    if (++tries === 1) throw noCode();
    return "code";
  });
  await expect(load()).resolves.toBe("code");
});

it("a part whose code is gone while the server answers fails as before", async () => {
  await expect(later(() => Promise.reject(noCode()))()).rejects.toThrow(
    "dynamically imported",
  );
  serverAway = true;
  const bug = new TypeError("x is undefined");
  await expect(later(() => Promise.reject(bug))()).rejects.toBe(bug);
});

// Repair 2, B: whatever ends the outage, what waits asks again.
it("asks again when another request brings the connection back, and only once", async () => {
  const router = mount("/attention");
  await until(itemShown);
  serverAway = true;
  void router.navigate({ href: "/environments" });
  await until(() => text().includes("Nothing to show yet"), "the message");
  await tick(1100);
  expect(screen.getByRole("button", { name: "Retry now" })).toBeTruthy();
  serverAway = false;
  asked = [];
  // not the bar's own question: any request that gets an answer says so
  act(reportOnline);
  for (let i = 0; i < 10 && !rowsShown(); i++) await tick(20);
  expect(rowsShown()).toBe(true);
  expect(count("list")).toBe(1);
});

// Repair 2, E: the loader has asked (and tried again): arriving does not ask once more.
it("says the two-step failure with its reason from the start and never changes it", async () => {
  answer = () => 500;
  const services = createServices(startData);
  const read = services.queryClient.prefetchQuery(browsersQuery);
  for (let i = 0; i < 10; i++) await tick(200);
  await read;
  asked = [];
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <TwoStep />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  const said = screen.getByRole("alert").textContent;
  expect(said).toContain("The server had a problem.");
  await settle();
  expect(screen.getByRole("alert").textContent).toBe(said);
  expect(asked).toHaveLength(0);
});

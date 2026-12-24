import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { createServices, ServicesContext } from "../../lib/services";
import { startData } from "../../test-data";
import { fields } from "../../components/views/Fields";
import "./LogsPanel";
import { logQuery } from "./log-query";

vi.mock("../../components/views/RecordLink", () => ({
  RecordLink: ({ to, label }: { to: string; label: string }) => (
    <a href={to}>{label}</a>
  ),
}));

const answer = {
  state: "ok",
  lines: [
    { at: 1766397600000, severity: "info", text: "plain <b>bold</b> line" },
    {
      at: 1766397601000,
      severity: "error",
      text: "boom\nTraceback (most recent call last):\n  File x",
    },
  ],
  oldest: 1766397000,
  at_start: true,
};
const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status }));
const fetcher = vi.fn<(url: URL, init?: RequestInit) => Promise<Response>>(() =>
  json(answer),
);
/** What the panel asked, one entry per request: the address, the headers and the body. */
const asked = () =>
  fetcher.mock.calls.map(([url, init]) => ({
    url: String(url),
    headers: init?.headers as Record<string, string>,
    method: init?.method,
    body: JSON.parse(String(init?.body ?? "{}")) as Record<string, string>,
  }));
const last = () => asked().at(-1)!.body;

const value = {
  subject: "environment:3",
  sources: [
    { key: "postgres", label: "PostgreSQL" },
    { key: "odoo", label: "Odoo" },
  ],
};
beforeEach(() => {
  fetcher.mockClear();
  fetcher.mockImplementation(() => json(answer));
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function show(shown: object = value) {
  const services = createServices(startData);
  const Panel = fields.get("logs_panel")!;
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <Panel value={shown} node={{} as never} record={{} as never} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return userEvent.setup();
}

it("shows the latest lines of the first source at once, with no Search press", async () => {
  show();
  await screen.findByText("plain <b>bold</b> line");
  const first = asked()[0].body;
  expect(first).toMatchObject({
    subject: "environment:3",
    source: "postgres",
    limit: "500",
  });
  expect(first.since).toMatch(/^\d+$/);
  expect(document.querySelector("b")).toBeNull();
  expect(document.querySelectorAll("details")).toHaveLength(1);
});

it("says who reads a log when there is none to offer, and asks the server for nothing", () => {
  show({ subject: "environment:3", sources: [] });
  expect(
    screen.getByText(
      /^No logs to show here\. .*only administrators can read it\.$/,
    ),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
  expect(fetcher).not.toHaveBeenCalled();
});

it("leads to the logs of the server that have a page of their own, also without a log here", () => {
  const to = "/hosts/1?view=workspace&child=4#tab=logs_tab";
  show({ ...value, sources: [], links: [{ label: "PostgreSQL", to }] });
  expect(
    screen.getByRole("link", { name: "PostgreSQL" }).getAttribute("href"),
  ).toBe(to);
});

it("filters with the shared search bar, not native controls", async () => {
  show();
  await screen.findByText("plain <b>bold</b> line");
  expect(
    screen.getByRole("combobox", { name: "Search this list" }),
  ).toBeTruthy();
  expect(document.querySelector("select")).toBeNull();
  expect(document.querySelector('input[type="checkbox"]')).toBeNull();
  expect(screen.queryByRole("button", { name: "Search" })).toBeNull();
  expect(screen.getByRole("group", { name: /pages/i })).toBeTruthy();
});

it("sends typed text as text and the regex option as regex", async () => {
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  await user.type(
    screen.getByRole("combobox", { name: "Search this list" }),
    "a+{Enter}",
  );
  await waitFor(() => expect(last().text).toBe("a+"));
  await user.click(screen.getByRole("button", { name: "Search options" }));
  await user.click(await screen.findByText(/Search regular expression for/));
  await waitFor(() => expect(last().regex).toBe("a+"));
});

it("turns custom-filter conditions into source, severity and time limits", () => {
  const domain = JSON.stringify([
    "&",
    "&",
    ["source", "=", "odoo"],
    ["severity", "=", "warning"],
    ["at", ">=", "2026-12-22T10:00:00.000Z"],
  ]);
  const q = logQuery(new URLSearchParams({ domain }), "postgres", 0);
  expect(q.source).toBe("odoo");
  expect(q.severity).toBe("warning");
  expect(q.since).toBe("1797933600");
  expect(logQuery(new URLSearchParams(), "postgres", 1766400000).source).toBe(
    "postgres",
  );
});

it("says since when the log is shown, also while it is followed, and nothing otherwise", async () => {
  fetcher.mockImplementationOnce(() =>
    json({ ...answer, cursor: "c", shown_since: 1766397600000 }),
  );
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show();
  const note = "Only administrators see lines before 2025-12-22 10:00:00 UTC.";
  await screen.findByText(note);
  act(() => screen.getByRole("button", { name: "Live tail" }).click());
  await act(() => vi.advanceTimersByTimeAsync(2100));
  expect(last().cursor).toBe("c");
  expect(screen.getByText(note)).toBeTruthy();
  act(() => screen.getByRole("button", { name: "Live tail" }).click());
});

it("says what the server's operator has to do", async () => {
  show({ ...value, notice: "Update the agent on this server." });
  await screen.findByText("Update the agent on this server.");
});

it("says nothing about earlier lines to whoever reads them all", async () => {
  show();
  await screen.findByText("plain <b>bold</b> line");
  expect(screen.queryByText(/Only administrators/)).toBeNull();
});

it("says so when no lines match, with the shared empty state", async () => {
  fetcher.mockImplementationOnce(() => json({ state: "ok", lines: [] }));
  show();
  await screen.findByText("No lines match.");
});

const domainOf = (...leaves: unknown[]) =>
  JSON.stringify([...Array(leaves.length - 1).fill("&"), ...leaves]);

it("shows the default source and time as facets, and no Showing line", async () => {
  show();
  await screen.findByText("plain <b>bold</b> line");
  expect(screen.getByText("Source: PostgreSQL")).toBeTruthy();
  expect(screen.getByText("Time: last 24 hours")).toBeTruthy();
  expect(screen.queryByText(/^Showing /)).toBeNull();
});

it("shows each custom-filter condition as its own facet named by its field", async () => {
  const { facetLabels } = await import("../../components/views/domain-facets");
  const fields = [
    {
      key: "source",
      label: "Source",
      choices: [{ value: "odoo", label: "Odoo" }],
    },
    {
      key: "severity",
      label: "Severity",
      choices: [{ value: "error", label: "Error" }],
    },
    { key: "at", label: "Time", choices: [] },
  ];
  const domain = domainOf(
    ["source", "=", "odoo"],
    ["severity", "=", "error"],
    ["at", ">=", "2026-12-22"],
  );
  expect(facetLabels(domain, fields as never)).toEqual([
    "Source: Odoo",
    "Severity: Error",
    "Time ≥ 2026-12-22",
  ]);
  expect(
    facetLabels(JSON.stringify(["|", ["a", "=", 1], ["b", "=", 2]]), []),
  ).toEqual(["Custom filter"]);
});

it("removes one condition without touching the others", async () => {
  const { removeLeaf } = await import("../../components/views/domain-facets");
  const domain = domainOf(["a", "=", 1], ["b", "=", 2], ["c", "=", 3]);
  expect(JSON.parse(removeLeaf(domain, 1)!)).toEqual([
    "&",
    ["a", "=", 1],
    ["c", "=", 3],
  ]);
  expect(removeLeaf(domainOf(["a", "=", 1]), 0)).toBeUndefined();
});

it("shows the level once, coloured, with no separate severity column", async () => {
  show();
  await screen.findByText("plain <b>bold</b> line");
  const level = document.querySelector('[data-level="error"]')!;
  expect(level.textContent).toBe("ERROR");
  // the severity word is never a column of its own
  expect(screen.queryByText("error")).toBeNull();
  expect(screen.queryByText("info")).toBeNull();
});

it("keeps the search text out of every address: requests, export, page and history", async () => {
  const saved = vi.fn(() => "blob:logs");
  Object.defineProperty(URL, "createObjectURL", {
    value: saved,
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  const page = window.location.href;
  const pages = window.history.length;
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  await user.type(
    screen.getByRole("combobox", { name: "Search this list" }),
    "needle-x{Enter}",
  );
  await waitFor(() => expect(last().text).toBe("needle-x"));
  await user.click(screen.getByRole("button", { name: "Export" }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  const exported = asked().at(-1)!;
  expect(exported.url).toMatch(/\/api\/v1\/monitoring\/logs\/export\/$/);
  expect(exported.body.text).toBe("needle-x");
  for (const { url, method, headers } of asked()) {
    expect(url).not.toContain("?");
    expect(method).toBe("POST");
    expect(headers["X-CSRFToken"]).toBe(startData.csrf_token);
    expect(headers["Idempotency-Key"]).toBeUndefined();
  }
  expect(window.location.href).toBe(page);
  expect(window.history.length).toBe(pages);
  expect(document.body.innerHTML).not.toMatch(/(href|src)="[^"]*needle-x/);
});

it("says why an export was refused, on the page", async () => {
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  fetcher.mockImplementationOnce(() =>
    json({ state: "unavailable", message: "This server has no agent." }, 503),
  );
  await user.click(screen.getByRole("button", { name: "Export" }));
  await screen.findByText(/This server has no agent\./);
});

const REASON = "This regular expression is not valid.";
const box = () => screen.getByRole("combobox", { name: "Search this list" });
async function searchRegex(
  user: ReturnType<typeof userEvent.setup>,
  text: string,
) {
  await user.type(box(), text);
  await user.click(await screen.findByText(/Search regular expression for/));
}

it("says at the search field why an expression was refused, and goes on once it is corrected", async () => {
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  expect(box().getAttribute("aria-invalid")).toBeNull();
  fetcher.mockImplementationOnce(() => json({ regex: [REASON] }, 400));
  await searchRegex(user, "(");
  await screen.findByRole("combobox", { description: REASON });
  expect(box().getAttribute("aria-invalid")).toBe("true");
  expect(screen.getAllByRole("alert")).toHaveLength(1);
  expect(screen.queryByText(/Could not load/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  // the lines already shown stay
  expect(screen.getByText("plain <b>bold</b> line")).toBeTruthy();
  // correcting it and pressing Enter searches with the expression, not with plain text
  await user.type(box(), "a){Enter}");
  await waitFor(() => expect(last().regex).toBe("(a)"));
  expect(last().text).toBeUndefined();
  await waitFor(() => expect(box().getAttribute("aria-invalid")).toBeNull());
  expect(screen.queryByText(REASON)).toBeNull();
});

it("says at the search bar, where the time is chosen, why a time range was refused", async () => {
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  const range = "The time range is at most 24 hours.";
  fetcher.mockImplementationOnce(() => json({ since: [range] }, 400));
  await user.type(box(), "a{Enter}");
  await screen.findByRole("combobox", { description: range });
  expect(screen.queryByText(/Could not load/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

it("says at the search field why an export's expression was refused", async () => {
  const user = show();
  await screen.findByText("plain <b>bold</b> line");
  fetcher.mockImplementationOnce(() => json({ regex: [REASON] }, 400));
  await user.click(screen.getByRole("button", { name: "Export" }));
  await screen.findByRole("combobox", { description: REASON });
  expect(screen.queryByText(/Could not load/)).toBeNull();
});

it("marks the live tail's polls as background, so they do not keep a session alive", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  show();
  await screen.findByText("plain <b>bold</b> line");
  act(() => screen.getByRole("button", { name: "Live tail" }).click());
  await vi.advanceTimersByTimeAsync(2100);
  await waitFor(() => expect(asked().length).toBeGreaterThan(1));
  const [first, poll] = asked();
  expect(first.headers["X-SHISO-Background"]).toBeUndefined();
  expect(poll.headers["X-SHISO-Background"]).toBe("1");
});

/** Answers the test gives when it wants to, in any order. */
function heldAnswers() {
  const held: ((body: unknown, status?: number) => void)[] = [];
  fetcher.mockImplementation(
    () =>
      new Promise((resolve) =>
        held.push((body, status = 200) =>
          resolve(new Response(JSON.stringify(body), { status })),
        ),
      ),
  );
  return held;
}
const lineOf = (text: string) => ({
  state: "ok",
  lines: [{ severity: "info", text }],
  cursor: `after ${text}`,
});
const follow = () =>
  act(() => screen.getByRole("button", { name: "Live tail" }).click());

it("does not ask again while an answer of the live tail is still out", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const held = heldAnswers();
  show();
  await act(async () => held[0](lineOf("first")));
  follow();
  await act(() => vi.advanceTimersByTimeAsync(9000));
  expect(asked()).toHaveLength(2);
  await act(async () => held[1](lineOf("second")));
  await act(() => vi.advanceTimersByTimeAsync(2100));
  expect(asked()).toHaveLength(3);
  expect(last().cursor).toBe("after second");
});

it.each([200, 503])(
  "drops the late answer (%i) of what is no longer asked for",
  async (status) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const held = heldAnswers();
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    show();
    await act(async () => held[0](lineOf("first")));
    follow();
    await act(() => vi.advanceTimersByTimeAsync(2100));
    await user.type(box(), "other{Enter}"); // a search never waits for the poll
    await waitFor(() => expect(last().text).toBe("other"));
    await act(async () => held[2](lineOf("found")));
    await act(async () => held[1](lineOf("late"), status));
    expect(screen.getByText(/found/)).toBeTruthy();
    expect(screen.queryByText(/late/)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(last().cursor).toBe("after found"); // still following, from the new answer
  },
);

it("starts again, and does not add to old lines, when there is nothing to go on from", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  fetcher.mockImplementation(() => json(answer)); // without a cursor
  show();
  await screen.findByText("plain <b>bold</b> line");
  follow();
  await act(() => vi.advanceTimersByTimeAsync(2100));
  await waitFor(() => expect(asked()).toHaveLength(2));
  expect(screen.getAllByText("plain <b>bold</b> line")).toHaveLength(1);
});

it.each(["time_limit_hit", "scan_limit_hit", "truncated"])(
  "does not say that nothing matches when not every line was read (%s)",
  async (flag) => {
    fetcher.mockImplementationOnce(() =>
      json({ state: "ok", lines: [], [flag]: true }),
    );
    show();
    await screen.findByText(
      "Not every line was read. Narrow the time range to search further.",
    );
    expect(screen.queryByText("No lines match.")).toBeNull();
    expect(screen.queryByText(/More lines match/)).toBeNull();
  },
);

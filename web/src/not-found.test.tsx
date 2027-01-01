// What is not there, what is another person's and what may not be opened read the same.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, beforeAll, expect, it, vi } from "vitest";
import { App } from "./App";
import { startData, warmViews } from "./test-data";
import { makeRouter } from "./router";

const SAID = "This page does not exist, or you have no access to it.";
const metadata = {
  create: { allowed: false, reason: "Projects come with the contract." },
  hash: "not-found",
  actions: [],
  view_mode: ["list", "form"],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "List",
    children: [{ type: "field", key: "name", field: "name", label: "Name" }],
  },
  form: {
    type: "form",
    key: "form",
    label: "Project",
    title: "name",
    children: [{ type: "field", key: "name", field: "name", label: "Name" }],
  },
};
/** Commits have no page module of their own: theirs says which model it describes. */
const commits = {
  ...metadata,
  hash: "not-found-commits",
  resource: {
    model: "source.Commit",
    endpoint: "/api/v1/models/source.commit/",
    route: "/commits",
    label: "Commits",
  },
};
const mounted: ReturnType<typeof makeRouter>[] = [];
beforeAll(warmViews, 60_000);
async function settle() {
  for (const router of mounted.splice(0))
    await waitFor(() => {
      expect(router.state.isLoading).toBe(false);
      expect(router.state.status).toBe("idle");
    });
  cleanup();
}
afterEach(async () => {
  await settle();
  vi.unstubAllGlobals();
});

/** The server's answers: `views` for a page's description, `records` for its rows. */
function answer(views: number, records: number) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL | Request | string) => {
      const url = new URL(
        input instanceof Request ? input.url : input.toString(),
        "http://localhost",
      );
      const status = url.pathname.includes("/views/")
        ? views
        : url.pathname.includes("/models/")
          ? records
          : 200;
      const value =
        status !== 200
          ? { detail: status === 404 ? "Not found." : "Refused." }
          : url.pathname.includes("/views/")
            ? url.pathname.endsWith("/commits")
              ? commits
              : metadata
            : url.pathname.includes("/view-preferences/")
              ? { columns: ["name"] }
              : { count: 0, next: null, previous: null, results: [] };
      return new Response(JSON.stringify(value), {
        status,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
}

async function open(path: string) {
  const router = makeRouter(createMemoryHistory({ initialEntries: [path] }));
  mounted.push(router);
  render(<App startData={startData} router={router} />);
  const said = await screen.findByText(SAID, {}, { timeout: 5000 });
  return said.closest("section")!;
}
const links = (card: Element) =>
  [...card.querySelectorAll("a")].map((a) => a.getAttribute("href"));
const headings = () =>
  screen.queryAllByRole("heading").map((heading) => heading.textContent);

it("says the same of a missing record and of another person's, and leads to the list", async () => {
  answer(200, 404);
  let card = await open("/projects/5");
  const missing = card.textContent;
  expect(links(card)).toEqual(["/projects"]);
  await settle();
  answer(200, 403);
  card = await open("/projects/5");
  expect(card.textContent).toBe(missing);
  expect(links(card)).toEqual(["/projects"]);
});

// Servers is in nobody's menu here: the person may not open that list.
it.each([
  ["a record of it", "/hosts/5", 404, 404],
  ["its list", "/hosts", 404, 403],
  ["its New page", "/hosts/new", 404, 403],
])(
  "does not name a page the person may not open: %s",
  async (_, path, views, records) => {
    answer(views, records);
    const card = await open(path);
    // the first page of this person
    expect(links(card)).toHaveLength(1);
    expect(["/", "/attention"]).toContain(links(card)[0]);
    expect(headings().join(" ")).not.toMatch(/server|host/i);
    expect(document.title).not.toMatch(/server|host/i);
    expect(
      screen.queryByRole("navigation", { name: "Breadcrumb" })?.textContent ??
        "",
    ).not.toMatch(/server|host/i);
  },
);

it("says the same at an address that is no page at all", async () => {
  answer(404, 404);
  const card = await open("/no-such-kind");
  expect(links(card)).toHaveLength(1);
  expect(["/", "/attention"]).toContain(links(card)[0]);
});

it("says why nothing is added here and leads to the list of that kind", async () => {
  answer(200, 200);
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/projects/new"] }),
  );
  mounted.push(router);
  render(<App startData={startData} router={router} />);
  const why = await screen.findByText(
    metadata.create.reason,
    {},
    { timeout: 5000 },
  );
  expect(links(why.closest("section")!)).toEqual(["/projects"]);
});

// Commits are in no menu of this person, and the server describes them: the list may be opened.
it("leads to a list that no menu names, from a missing record of it", async () => {
  answer(200, 404);
  expect(links(await open("/commits/5"))).toEqual(["/commits"]);
});

it("leads to a list that no menu names, from its New page", async () => {
  answer(200, 200);
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/commits/new"] }),
  );
  mounted.push(router);
  render(<App startData={startData} router={router} />);
  const why = await screen.findByText(
    metadata.create.reason,
    {},
    { timeout: 5000 },
  );
  expect(links(why.closest("section")!)).toEqual(["/commits"]);
});

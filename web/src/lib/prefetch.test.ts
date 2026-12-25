import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createServices } from "./services";
import { createPrefetch, endPrefetching } from "./prefetch";
import { PREFETCH_INTENT_MS } from "./limits";
import { startData } from "../test-data";

const related = (route: string) => ({
  type: "tab",
  children: [
    {
      type: "field",
      widget: "related_records",
      target_filter: "within_project",
      related: { endpoint: `/api/v1/models${route}/` },
    },
  ],
});
const form = {
  type: "form",
  children: [related("/operations"), related("/incidents")],
};
const urls: { url: string; background: boolean }[] = [];
beforeEach(() => {
  vi.useFakeTimers();
  urls.length = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
    const path = new URL(String(url)).pathname;
    const headers = init?.headers as Record<string, string> | undefined;
    urls.push({
      url: path,
      background: Boolean(headers?.["X-SHISO-Background"]),
    });
    const body = path.startsWith("/api/v1/views/")
      ? {
          hash: "h",
          resource: { endpoint: "/api/v1/models/tenancy.project/" },
          ...(path.endsWith("/tabbed") ? { form } : {}),
        }
      : { id: 1 };
    return Promise.resolve(Response.json(body));
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});
const setup = () => createPrefetch(createServices(startData));

it("waits for the pointer to rest and fetches only the last target of a sweep", async () => {
  const prefetch = setup();
  for (const id of [1, 2, 3, 4])
    prefetch.record("/api/v1/models/agents.host/", id);
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS - 1);
  expect(urls).toEqual([]);
  await vi.advanceTimersByTimeAsync(2);
  expect(urls).toEqual([
    { url: "/api/v1/models/agents.host/4", background: true },
  ]);
});

it("does not read a fresh record again", async () => {
  const prefetch = setup();
  prefetch.record("/api/v1/models/agents.host/", 7);
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS + 1);
  prefetch.record("/api/v1/models/agents.host/", 7);
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS + 1);
  expect(urls).toHaveLength(1);
});

it("reads the view metadata and the record of an app route, in the background", async () => {
  const prefetch = setup();
  prefetch.path("/projects/3?view=workspace");
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS + 1);
  expect(urls).toEqual([
    { url: "/api/v1/views/projects", background: true },
    { url: "/api/v1/models/tenancy.project/3", background: true },
  ]);
});

it("reads the related rows a record page opens on, and not those of its other tabs", async () => {
  await setup().load("/tabbed/3", "view=workspace");
  expect(urls.map((entry) => entry.url)).toEqual([
    "/api/v1/views/tabbed",
    "/api/v1/models/tenancy.project/3",
    "/api/v1/models/operations/",
  ]);
});

it("reads only the view metadata of a list route", async () => {
  const prefetch = setup();
  prefetch.path("/projects");
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS + 1);
  expect(urls.map((entry) => entry.url)).toEqual(["/api/v1/views/projects"]);
});

it("reads nothing for a client action route", async () => {
  const prefetch = setup();
  prefetch.path("/attention");
  prefetch.path("/nowhere/3");
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS + 1);
  expect(urls).toEqual([]);
});

it("reads nothing once sign out has started", async () => {
  const services = createServices(startData);
  const prefetch = createPrefetch(services);
  prefetch.record("/api/v1/models/agents.host/", 1);
  endPrefetching(services.queryClient);
  prefetch.record("/api/v1/models/agents.host/", 2);
  await vi.advanceTimersByTimeAsync(PREFETCH_INTENT_MS * 2);
  expect(urls).toEqual([]);
});

it("reads the related list of a record's first tab before the page shows, and no other tab's", async () => {
  const related = (model: string) => ({
    type: "field",
    target_filter: "project",
    table: true,
    related: { endpoint: `/api/v1/models/${model}/` },
  });
  vi.mocked(globalThis.fetch).mockImplementation((url) => {
    const path = new URL(String(url)).pathname;
    urls.push({ url: path, background: false });
    return Promise.resolve(
      Response.json(
        path.startsWith("/api/v1/views/")
          ? {
              hash: "h",
              actions: [],
              resource: { endpoint: "/api/v1/models/tenancy.project/" },
              form: {
                children: [
                  { type: "tab", children: [related("source.repository")] },
                  { type: "tab", children: [related("monitoring.incident")] },
                ],
              },
            }
          : { id: 3, results: [] },
      ),
    );
  });
  await setup().load("/projects/3", "?view=workspace");
  expect(urls.map((entry) => entry.url)).toEqual([
    "/api/v1/views/projects",
    "/api/v1/models/tenancy.project/3",
    "/api/v1/models/source.repository/",
  ]);
});

it("asks for the list's chunk only when the first tab draws a table", async () => {
  const list = vi.fn(() => Promise.resolve());
  const part = (field: { related?: { list?: object } }) =>
    field.related?.list ? list() : undefined;
  await setup().load("/tabbed/3", "", undefined, part);
  expect(list).not.toHaveBeenCalled();
  const drawn = form.children[0].children[0].related as { list?: object };
  drawn.list = {};
  try {
    const part = (field: { related?: { list?: object } }) =>
      field.related?.list ? list() : undefined;
    await setup().load("/tabbed/3", "", undefined, part);
  } finally {
    delete drawn.list;
  }
  expect(list).toHaveBeenCalledOnce();
});

it("holds the page until the code of a part of its first tab is in", async () => {
  const description = { type: "field", widget: "module_description" };
  vi.mocked(globalThis.fetch).mockImplementation((url) =>
    Promise.resolve(
      Response.json(
        new URL(String(url)).pathname.startsWith("/api/v1/views/")
          ? {
              hash: "h",
              actions: [],
              resource: { endpoint: "/api/v1/models/modules.module/" },
              form: { children: [{ type: "tab", children: [description] }] },
            }
          : { id: 3 },
      ),
    ),
  );
  let arrive!: () => void;
  const code = new Promise<void>((done) => (arrive = done));
  let shown = false;
  const loading = setup()
    .load("/modules/3", "", undefined, (field) =>
      field.widget === "module_description" ? code : undefined,
    )
    .then(() => (shown = true));
  await vi.advanceTimersByTimeAsync(50);
  expect(shown).toBe(false);
  arrive();
  await loading;
  expect(shown).toBe(true);
});

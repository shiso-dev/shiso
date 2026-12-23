import { afterEach, expect, it, vi } from "vitest";
import { exportCSV } from "./export-csv";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
it("downloads the current filter and sort without a cursor and reports truncation", async () => {
  const fetcher = vi.fn(async (...args: [RequestInfo | URL, RequestInit?]) => {
    expect(args[1]?.credentials).toBe("same-origin");
    return new Response("\ufeffName\r\nSafe\r\n", {
      headers: {
        "Content-Disposition":
          'attachment; filename="environments-2026-10-30.csv"',
        "X-Export-Truncated": "true",
        "X-Export-Row-Limit": "10000",
      },
    });
  });
  vi.stubGlobal("fetch", fetcher);
  const create = vi.fn(() => "blob:export");
  Object.defineProperty(URL, "createObjectURL", {
    value: create,
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  const message = await exportCSV(
    "tenancy.Environment",
    new URLSearchParams(
      "filter=staging&search=ERP&ordering=-name&group_by=kind&expanded=staging&cursor=opaque&group_cursor.staging=next&group_start.staging=25&start=25",
    ),
  );
  const url = new URL(
    fetcher.mock.calls[0][0] as string,
    window.location.origin,
  );
  expect(Object.fromEntries(url.searchParams)).toEqual({
    filter: "staging",
    search: "ERP",
    ordering: "-name",
    group_by: "kind",
  });
  expect(message).toContain("10,000");
  expect(create).toHaveBeenCalledOnce();
  expect(click).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls[0][1]).toMatchObject({
    credentials: "same-origin",
    mode: "same-origin",
  });
});
it("reports a refused export without downloading", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(null, { status: 403 })),
  );
  await expect(
    exportCSV("tenancy.Environment", new URLSearchParams()),
  ).rejects.toThrow("not allowed");
});

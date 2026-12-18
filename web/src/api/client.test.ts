import { afterEach, expect, it, vi } from "vitest";
import { createApiClient, writeJSON } from "./client";

afterEach(() => vi.unstubAllGlobals());

it("uses the current origin, session credentials and the server's CSRF token", async () => {
  const fetch = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ id: 7, name: "Acme", slug: "acme" }), {
      headers: { "Content-Type": "application/json" },
      status: 201,
    }),
  );
  vi.stubGlobal("fetch", fetch);
  const { data, error } = await createApiClient("server-csrf").POST(
    "/api/v1/models/tenancy.client/",
    { body: { name: "Acme", slug: "acme" } },
  );
  const request = fetch.mock.calls[0][0] as Request;
  expect(request.url).toBe(
    `${window.location.origin}/api/v1/models/tenancy.client/`,
  );
  expect(request.credentials).toBe("same-origin");
  expect(request.mode).toBe("same-origin");
  expect(request.headers.get("X-CSRFToken")).toBe("server-csrf");
  expect(await request.json()).toEqual({ name: "Acme", slug: "acme" });
  expect(data?.id).toBe(7);
  expect(error).toBeUndefined();
});

it("leaves a refused request available to the caller as an error", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "Permission denied." }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
  const { data, error, response } = await createApiClient("server-csrf").GET(
    "/api/v1/models/tenancy.client/",
  );
  expect(data).toBeUndefined();
  expect(error).toEqual({ detail: "Permission denied." });
  expect(response.status).toBe(403);
});

it("puts an Idempotency-Key on every mutating request and none on a read", async () => {
  const fetch = vi.fn().mockImplementation(
    async () =>
      new Response("{}", {
        headers: { "Content-Type": "application/json" },
        status: 200,
      }),
  );
  vi.stubGlobal("fetch", fetch);
  const api = createApiClient("csrf");
  await api.POST("/api/v1/models/tenancy.client/", {
    body: { name: "A", slug: "a" },
  });
  await api.POST("/api/v1/models/tenancy.client/", {
    body: { name: "A", slug: "a" },
  });
  await api.GET("/api/v1/models/tenancy.client/");
  const keys = fetch.mock.calls.map((call) =>
    (call[0] as Request).headers.get("Idempotency-Key"),
  );
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBeTruthy();
  expect(keys[1]).not.toBe(keys[0]); // each click is its own intent
  expect(keys[2]).toBeNull();
});

it("keeps the key a caller sets for a retry of the same intent", async () => {
  const fetch = vi
    .fn()
    .mockImplementation(async () => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  await createApiClient("csrf").POST("/api/v1/models/tenancy.client/", {
    body: { name: "A", slug: "a" },
    headers: { "Idempotency-Key": "retry-1" },
  });
  expect(
    (fetch.mock.calls[0][0] as Request).headers.get("Idempotency-Key"),
  ).toBe("retry-1");
});

it("writeJSON sends a fresh key per call and the given key on a retry", async () => {
  const fetch = vi
    .fn()
    .mockImplementation(async () => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetch);
  await writeJSON("/api/v1/models/tenancy.client/", "POST", "csrf", { a: 1 });
  await writeJSON("/api/v1/models/tenancy.client/", "POST", "csrf", { a: 1 });
  await writeJSON(
    "/api/v1/models/tenancy.client/",
    "POST",
    "csrf",
    { a: 1 },
    "kept",
  );
  const sent = fetch.mock.calls.map(
    (call) => (call[1] as RequestInit).headers as Record<string, string>,
  );
  expect(sent[0]["Idempotency-Key"]).toBeTruthy();
  expect(sent[1]["Idempotency-Key"]).not.toBe(sent[0]["Idempotency-Key"]);
  expect(sent[2]["Idempotency-Key"]).toBe("kept");
});

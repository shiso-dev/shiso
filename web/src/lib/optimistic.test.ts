import { afterEach, describe, expect, it, vi } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import { ApiError, WriteError } from "../api/client";
import { NetworkError } from "../api/connection";
import { closeErrorDialog, currentErrorDialog } from "./error-dialog";
import { optimistic } from "./optimistic";
import { patchPreferences } from "./use-save-preferences";
import { createServices } from "./services";
import { preferencesQuery } from "./interface-state";
import { startData } from "../test-data";

type V = { name: string; tags: string[] };
const key = ["thing"];
function clientWith(value: V) {
  const client = new QueryClient();
  client.setQueryData(key, value);
  return client;
}
const name = (client: QueryClient) => client.getQueryData<V>(key)?.name;
afterEach(closeErrorDialog);

describe("optimistic", () => {
  it("keeps a second change started in the same tick when the first fails", async () => {
    const client = clientWith({ name: "old", tags: [] });
    let fail: (error: Error) => void = () => {};
    const first = optimistic<V, void>(client, key, {
      apply: (v) => ({ ...v, name: "new" }),
      send: () => new Promise<void>((_, reject) => (fail = reject)),
    });
    const second = optimistic<V, void>(client, key, {
      apply: (v) => ({ ...v, tags: ["pinned"] }),
      send: () => new Promise<void>(() => {}),
    });
    await vi.waitFor(() =>
      expect(client.getQueryData<V>(key)).toEqual({
        name: "new",
        tags: ["pinned"],
      }),
    );
    fail(new NetworkError());
    expect(await first).toBe(false);
    expect(client.getQueryData<V>(key)).toEqual({
      name: "old",
      tags: ["pinned"],
    });
    void second;
  });

  it("shows the change at once and keeps the answer from the server", async () => {
    const client = clientWith({ name: "old", tags: [] });
    let release: (value: string) => void = () => {};
    const done = optimistic<V, string>(client, key, {
      apply: (v) => ({ ...v, name: "new" }),
      send: () => new Promise<string>((resolve) => (release = resolve)),
      settle: (answer) => ({ name: answer, tags: [] }),
    });
    await vi.waitFor(() => expect(name(client)).toBe("new"));
    release("from server");
    expect(await done).toBe(true);
    expect(name(client)).toBe("from server");
  });

  it.each([
    ["a refusal", new WriteError(403, { detail: "No." }), "message"],
    ["a server crash", new ApiError(500, { error_id: "e1" }), "full"],
  ])("%s rolls back and opens the dialog", async (_, error, kind) => {
    const client = clientWith({ name: "old", tags: [] });
    const saved = await optimistic<V, string>(client, key, {
      apply: (v) => ({ ...v, name: "new" }),
      send: () => Promise.reject(error),
    });
    expect(saved).toBe(false);
    expect(name(client)).toBe("old");
    expect(currentErrorDialog()?.kind).toBe(kind);
  });

  it("rolls back a network failure without a dialog", async () => {
    const client = clientWith({ name: "old", tags: [] });
    await optimistic<V, string>(client, key, {
      apply: (v) => ({ ...v, name: "new" }),
      send: () => Promise.reject(new NetworkError()),
    });
    expect(name(client)).toBe("old");
    expect(currentErrorDialog()).toBeNull();
  });

  it("does not undo a second change when the first one fails", async () => {
    const client = clientWith({ name: "old", tags: [] });
    let fail: (reason: unknown) => void = () => {};
    const first = optimistic<V, string>(client, key, {
      apply: (v) => ({ ...v, name: "first" }),
      send: () => new Promise<string>((_, reject) => (fail = reject)),
    });
    await vi.waitFor(() => expect(name(client)).toBe("first"));
    let finish: (value: string) => void = () => {};
    const second = optimistic<V, string>(client, key, {
      apply: (v) => ({ ...v, tags: ["second"] }),
      send: () => new Promise<string>((resolve) => (finish = resolve)),
    });
    await vi.waitFor(() =>
      expect(client.getQueryData<V>(key)?.tags).toEqual(["second"]),
    );
    fail(new WriteError(409, { detail: "Conflict." }));
    expect(await first).toBe(false);
    // The first change is gone, the second is still shown while it is in flight.
    expect(client.getQueryData<V>(key)).toEqual({
      name: "old",
      tags: ["second"],
    });
    finish("ok");
    expect(await second).toBe(true);
    expect(client.getQueryData<V>(key)).toEqual({
      name: "old",
      tags: ["second"],
    });
  });

  it("cancels reads of the key that are in flight", async () => {
    const client = clientWith({ name: "old", tags: [] });
    const cancel = vi.spyOn(client, "cancelQueries");
    await optimistic<V, string>(client, key, {
      apply: (v) => v,
      send: () => Promise.resolve("ok"),
    });
    expect(cancel).toHaveBeenCalledWith({ queryKey: key });
  });
});

describe("preferences are optimistic", () => {
  const setup = () => {
    const services = createServices(startData);
    services.queryClient.setQueryData(preferencesQuery.queryKey, {
      start_page: "attention",
      start_project: null,
      action_views: { "/projects": "card" },
      theme: "light",
    });
    return services;
  };
  const view = (s: ReturnType<typeof setup>) =>
    s.queryClient.getQueryData<{ action_views: Record<string, string> }>(
      preferencesQuery.queryKey,
    )?.action_views["/projects"];

  it("keeps the value from the server on success", async () => {
    const services = setup();
    services.data.write = (() =>
      Promise.resolve({
        start_page: "attention",
        start_project: null,
        action_views: { "/projects": "list" },
        theme: "light",
      })) as typeof services.data.write;
    expect(
      await patchPreferences(services, {
        action_views: { "/projects": "list" },
      }),
    ).toBe(true);
    expect(view(services)).toBe("list");
  });
  it.each([
    ["refusal", new WriteError(403, { detail: "No." }), "message"],
    ["500", new ApiError(500, { error_id: "e1" }), "full"],
    ["network failure", new NetworkError(), null],
  ])("rolls back on a %s", async (_, error, kind) => {
    const services = setup();
    services.data.write = (() =>
      Promise.reject(error)) as typeof services.data.write;
    expect(
      await patchPreferences(services, {
        action_views: { "/projects": "list" },
      }),
    ).toBe(false);
    expect(view(services)).toBe("card");
    expect(currentErrorDialog()?.kind ?? null).toBe(kind);
  });
});

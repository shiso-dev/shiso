import { act, renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useRecordForm } from "./use-record-form";
import type { ModelConfig, ViewMetadata } from "./view-types";

vi.mock("./services", () => ({
  useServices: () => ({
    startData: { csrf_token: "t" },
    // the read after a save that never comes
    queryClient: {
      setQueryData: () => undefined,
      invalidateQueries: () => new Promise(() => undefined),
    },
  }),
}));

it("answers a save without waiting for the read, and creates a new record once", async () => {
  const fetch = vi.fn(async () => new Response('{"id":3}', { status: 201 }));
  vi.stubGlobal("fetch", fetch);
  const { result } = renderHook(() =>
    useRecordForm({
      config: { endpoint: "/api/v1/models/tenancy.client/" } as ModelConfig,
      metadata: {
        create: { allowed: true },
        form: { type: "form", key: "form", label: "Client" },
      } as ViewMetadata,
    }),
  );
  await act(async () => {
    expect(await result.current.save()).toEqual({ id: 3 });
    expect(await result.current.save()).toBeNull();
  });
  expect(fetch).toHaveBeenCalledTimes(1);
  vi.unstubAllGlobals();
}, 5000);

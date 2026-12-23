import { expect, it, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useScanRunning } from "./use-scan-running";

const queryClient = new QueryClient();
const read = vi.fn();
vi.mock("./services", () => ({
  useServices: () => ({ data: { read }, queryClient }),
}));

// SCANBTN: the server form follows its scan, and when it ends the record is read again, so the
// Scan button is allowed again without a reload.
it("refreshes the server's record when its scan ends", async () => {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  read.mockResolvedValue({ results: [{ status: "Running" }] });
  const refresh = vi.spyOn(queryClient, "invalidateQueries");
  const { result } = renderHook(
    () => useScanRunning("/api/v1/models/agents.host/", "7", true),
    { wrapper },
  );
  await waitFor(() => expect(result.current).toBe(true));
  expect(refresh).not.toHaveBeenCalled();
  read.mockResolvedValue({ results: [{ status: "Succeeded" }] });
  await queryClient.invalidateQueries({ queryKey: ["scan-running", "7"] });
  await waitFor(() => expect(result.current).toBe(false));
  expect(refresh).toHaveBeenCalledWith({
    queryKey: ["record", "/api/v1/models/agents.host/", "7"],
  });
});

import { expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useRecordForm } from "./use-record-form";

vi.mock("./services", () => ({
  useServices: () => ({ queryClient: {}, startData: {} }),
}));

it("keeps what a person is typing when the record is read again", () => {
  const metadata = {
    form: {
      children: [
        { key: "location", field: "location", input: { type: "text" } },
      ],
    },
  } as never;
  const { result, rerender } = renderHook(
    (record) =>
      useRecordForm({ config: {} as never, metadata, record: record as never }),
    { initialProps: { id: 1, location: "Muscat", health: 1 } },
  );
  act(() => result.current.set("location", "Sohar"));
  rerender({ id: 1, location: "Nizwa", health: 2 });
  expect(result.current.values.location).toBe("Sohar");
});

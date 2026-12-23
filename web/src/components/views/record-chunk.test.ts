import { expect, it, vi } from "vitest";

const evaluated = vi.hoisted(() => vi.fn());
vi.mock("./RecordPage", () => {
  evaluated();
  return { RecordPage: () => null };
});
import { loadViews } from "./CollectionView";

// A record route holds the old screen until the record page's own chunk is in too (0175): else
// the first record of a session draws its frame over an empty body while that chunk loads.
it(
  "loadViews brings in the record page chunk for a record address",
  { timeout: 60_000 },
  async () => {
    await Promise.all(loadViews("/environments/1", ""));
    expect(evaluated).toHaveBeenCalled();
  },
);

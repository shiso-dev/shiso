import { afterAll, describe, expect, it } from "vitest";
import { loadViews } from "./CollectionView";

// The route loader holds the screen until these chunks are in (decision 0175), so a page never
// shows its frame with an empty body while a lazy view loads.
describe("loadViews", () => {
  const started: Promise<unknown>[] = [];
  const count = (path: string, search = "") => {
    const loads = loadViews(path, search);
    started.push(...loads);
    return loads.length;
  };
  // The imports this starts must finish before the test environment is torn down.
  afterAll(() => Promise.all(started), 60_000);

  it("loads the one view the address names", () => {
    expect(count("/projects", "?view=card")).toBe(1);
    expect(count("/projects", "?view=list")).toBe(1);
  });
  it("loads list and cards when the saved choice may decide", () => {
    expect(count("/projects")).toBe(2);
  });
  it("adds the grouped list for a grouped page", () => {
    expect(count("/projects", "?view=list&group_by=client")).toBe(2);
  });
  it("loads the record page and its form, and the workspace for a workspace", () => {
    expect(count("/projects/1", "?view=workspace")).toBe(3);
    expect(count("/environments/3")).toBe(2);
  });
});

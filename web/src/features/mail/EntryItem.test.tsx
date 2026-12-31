import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Entry } from "./thread";
import { EntryItem } from "./EntryItem";

vi.mock("../../lib/services", () => ({
  useServices: () => ({ startData: {}, queryClient: {} }),
}));

const entry: Entry = {
  id: 1,
  kind: "tracking",
  author: null,
  body: "Operations allowed on this server.",
  created_at: "2027-01-03T10:00:00Z",
  edited_at: null,
  created: false,
  changes: [],
  attachments: [],
  can_edit: false,
  can_delete: false,
};

describe("a line of the program", () => {
  it("shows its own words", () => {
    render(<EntryItem entry={entry} path="/x/" afterDelete={() => null} />);
    expect(screen.getByText(entry.body)).toBeInTheDocument();
    expect(screen.queryByText("A change you cannot see.")).toBeNull();
  });
});

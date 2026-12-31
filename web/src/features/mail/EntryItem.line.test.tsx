import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { EntryItem } from "./EntryItem";

it("shows a history line that is not a changed field", () => {
  const services = createServices(startData);
  const entry = {
    id: 1,
    kind: "tracking" as const,
    author: null,
    body: "Developer on Acme (client) granted",
    created_at: new Date().toISOString(),
    edited_at: null,
    created: false,
    changes: [],
    attachments: [],
    can_edit: false,
    can_delete: false,
  };
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <EntryItem entry={entry as never} path="/t/" afterDelete={() => null} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  expect(screen.getByText("Developer on Acme (client) granted")).toBeTruthy();
  expect(screen.queryByText("A change you cannot see.")).toBeNull();
});

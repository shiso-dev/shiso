import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import PermissionsSection from "./PermissionsSection";

const REASON = "Does not count without View projects.";
const choices = [
  { value: "same", label: "Same as role" },
  { value: "none", label: "None" },
  { value: "all", label: "All" },
];
const lost = {
  grant: 7,
  role: "Developer",
  role_level: "all",
  effective_level: "none",
  reason: REASON,
};
const administrator = {
  grant: 8,
  role: "Administrator",
  role_level: "all",
  effective_level: "all",
};

function mount(lines: unknown[], over: string | null) {
  const services = createServices(startData);
  const row = {
    capability: "add_clients",
    label: "Add clients",
    help: "Help.",
    group: "Projects",
    override: over,
    differs: false,
    choices,
    lines,
  };
  return render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <PermissionsSection
          value={[row] as never}
          record={{ id: 3, grants: [], actions: {} } as never}
          node={{} as never}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
}
afterEach(cleanup);

it("says the level that counts beside the reason, on one line", () => {
  mount([lost], null);
  expect(screen.getByText(`None. ${REASON}`)).toBeTruthy();
});

it("shows the level that counts where a line says why, with several lines", () => {
  // a level waiting behind an Administrator line must not bring the role's level back
  mount([lost, administrator], "all");
  const cell = screen.getByText(REASON, { exact: false }).closest("td");
  expect(cell?.textContent).toBe(`None (role: All). ${REASON}`);
});

// "Different for": an environment has no menu entry and is a link all the same.
import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";

afterEach(() => vi.unstubAllGlobals());

const action = {
  type: "client" as const,
  tag: "settings_section",
  parameters: { section: "widgets" },
};
const page = {
  key: "widgets",
  label: "Widgets",
  route: "/settings/widgets",
  action,
};
const section = {
  inherited_settings: {},
  form: [],
  different_for: [
    {
      model: "tenancy.environment",
      level: "environment",
      id: "7",
      name: "Live",
      settings: [],
    },
  ],
};

it("links an environment to its tab Settings", async () => {
  const apps = [{ key: "settings", label: "Settings", items: [page] }];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) =>
      Response.json(
        input.toString().includes("client-actions") ? action : section,
      ),
    ),
  );
  render(
    <App
      startData={{
        ...startData,
        navigation: { ...startData.navigation, apps },
      }}
      router={makeRouter(
        createMemoryHistory({ initialEntries: ["/settings/widgets"] }),
      )}
    />,
  );
  const link = await screen.findByRole(
    "link",
    { name: "Live" },
    { timeout: 5000 },
  );
  expect(link.getAttribute("href")).toBe("/environments/7#tab=settings");
});

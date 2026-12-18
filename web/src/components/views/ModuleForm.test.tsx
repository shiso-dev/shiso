import { expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { fields } from "./Fields";
import { ModuleDescription } from "./ModuleDescription";
import "./FormView"; // registers every field widget, as the app does

function widget(name: string, value: unknown, label: string, record = {}) {
  const Widget = fields.get(name)!;
  return render(
    <Widget
      value={value}
      node={{ label } as never}
      record={{ id: 1, ...record } as never}
    />,
  );
}

it("shows the module header: icon, name, summary and state, with no 'Module' label", () => {
  widget("module_header", "", "", {
    name: "base",
    summary: "Clients, projects, people and access",
    state_label: "Installed",
    icon_url: "/api/v1/modules/base/description/icon.svg",
  });
  const icon = screen.getByRole("img", { name: "base icon" });
  expect(icon.getAttribute("src")).toBe(
    "/api/v1/modules/base/description/icon.svg",
  );
  expect(screen.getByText("base")).toBeTruthy();
  expect(screen.getByText("Clients, projects, people and access")).toBeTruthy();
  expect(screen.getByText("Installed")).toBeTruthy();
  expect(screen.queryByText(/^Module$/)).toBeNull();
});

it("draws no icon when the module has none", () => {
  widget("module_header", "", "", {
    name: "example",
    summary: "s",
    state_label: "Available",
    icon_url: "",
  });
  expect(screen.queryByRole("img")).toBeNull();
});

it("groups permission changes under their group as chips with the label only", () => {
  widget(
    "permission_chips",
    [
      { change: "Manage clients", group: "Clients" },
      { change: "View clients", group: "Clients" },
      { change: "Use servers", group: "Servers" },
    ],
    "Needs your confirmation",
  );
  expect(screen.getAllByText("Needs your confirmation")).toHaveLength(1);
  const clients = screen.getByRole("group", { name: "Clients" });
  expect(
    within(clients)
      .getAllByRole("listitem")
      .map((li) => li.textContent),
  ).toEqual(["Manage clients", "View clients"]);
  const servers = screen.getByRole("group", { name: "Servers" });
  expect(within(servers).getAllByRole("listitem")).toHaveLength(1);
  expect(document.body.textContent).not.toMatch(/adds the permission/i);
});

it("shows models, menus and controllers as labels with the technical name on hover", () => {
  widget(
    "label_list",
    [
      { label: "Client", name: "tenancy.Client" },
      { label: "Project", name: "tenancy.Project" },
    ],
    "Models",
  );
  const items = screen.getAllByRole("listitem");
  expect(items.map((li) => li.textContent)).toEqual(
    expect.arrayContaining([expect.stringContaining("Client")]),
  );
  expect(document.querySelector('[title="tenancy.Client"]')).not.toBeNull();
  expect(document.body.textContent).not.toContain(",");
});

it("sizes the description frame to its page, so the frame has no scrollbar of its own", () => {
  render(<ModuleDescription url="/d/" label="Description" />);
  const frame = screen.getByTitle("Description") as HTMLIFrameElement;
  expect(frame.getAttribute("sandbox")).toBe("allow-same-origin");
  Object.defineProperty(frame, "contentDocument", {
    configurable: true,
    value: document.implementation.createHTMLDocument("page"),
  });
  Object.defineProperty(
    frame.contentDocument!.documentElement,
    "scrollHeight",
    {
      configurable: true,
      value: 1234,
    },
  );
  fireEvent.load(frame);
  expect(frame.style.height).toBe("1234px");
});

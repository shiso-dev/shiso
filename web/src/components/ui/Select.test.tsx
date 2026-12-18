import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ChoiceList, Select } from "./Select";

const options = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

it("shows the placeholder, opens a listbox, ticks the chosen item and reports a pick", async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  render(
    <Select
      label="Appearance"
      value=""
      placeholder="Choose a theme"
      options={options}
      onChange={change}
    />,
  );
  const trigger = screen.getByRole("button", { name: /Appearance/ });
  expect(trigger.textContent).toContain("Choose a theme");
  await user.tab();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("listbox")).toBeTruthy();
  await user.keyboard("{ArrowDown}{ArrowDown}{Enter}");
  expect(change).toHaveBeenCalledWith("dark");
});

it("marks the chosen option and works by keyboard with typeahead", async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  render(
    <Select
      label="Appearance"
      value="light"
      options={options}
      onChange={change}
    />,
  );
  await user.tab();
  await user.keyboard("{Enter}");
  const chosen = screen.getByRole("option", { name: "Light" });
  expect(chosen.getAttribute("aria-selected")).toBe("true");
  expect(chosen.querySelector("svg.lucide-check")).toBeTruthy();
  await user.keyboard("Da");
  await user.keyboard("{Enter}");
  expect(change).toHaveBeenCalledWith("dark");
});

it("a multiple choice list reports every ticked value", async () => {
  const user = userEvent.setup();
  const change = vi.fn();
  render(
    <ChoiceList
      label="Values"
      value={["light"]}
      options={options}
      onChange={change}
    />,
  );
  await user.click(screen.getByRole("option", { name: "Dark" }));
  expect(change).toHaveBeenCalledWith(["light", "dark"]);
});

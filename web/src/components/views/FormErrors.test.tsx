import { useRef } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { RecordForm } from "../../lib/use-record-form";
import { useFocusProblems } from "./FormErrors";

afterEach(cleanup);

const form = { errors: { fields: {}, alert: [] } } as unknown as RecordForm;

function Form({ first }: { first: true | "unless typing" }) {
  const root = useRef<HTMLFormElement>(null);
  useFocusProblems(root, form, first);
  return (
    <form ref={root}>
      <div data-field>
        <input aria-label="Name" defaultValue="Gamma" />
        <input aria-label="Role" />
      </div>
      <button type="button">Kind</button>
    </form>
  );
}
const frame = () =>
  act(() => new Promise((done) => requestAnimationFrame(done)));
const focused = () => document.activeElement?.getAttribute("aria-label");

it.each([true, "unless typing"] as const)(
  "a form that opens takes the focus to its first field (%s)",
  async (first) => {
    render(<Form first={first} />);
    await frame();
    expect(focused()).toBe("Name");
  },
);

it.each([true, "unless typing"] as const)(
  "but not from a person who is in another field by then (%s)",
  async (first) => {
    render(<Form first={first} />);
    screen.getByLabelText("Role").focus();
    await frame();
    await userEvent.keyboard("Finance director");
    expect(screen.getByLabelText("Role")).toHaveProperty(
      "value",
      "Finance director",
    );
    expect(screen.getByLabelText("Name")).toHaveProperty("value", "Gamma");
  },
);

it.each([true, "unless typing"] as const)(
  "nor from a list of choices or a button of the form (%s)",
  async (first) => {
    render(<Form first={first} />);
    screen.getByText("Kind").focus();
    await frame();
    expect(document.activeElement?.textContent).toBe("Kind");
  },
);

it("a new form takes the focus from the field it was opened from", async () => {
  render(<input aria-label="Search" />);
  screen.getByLabelText("Search").focus();
  render(<Form first />);
  await frame();
  expect(focused()).toBe("Name");
});

it("a window that has taken the focus itself hands it to the first field", async () => {
  render(
    <div tabIndex={-1} data-testid="window">
      <Form first />
    </div>,
  );
  screen.getByTestId("window").focus();
  await frame();
  expect(focused()).toBe("Name");
});

it("nor from a note written beside the form, begun before that frame", async () => {
  render(<textarea aria-label="Note" />);
  render(<Form first />);
  screen.getByLabelText("Note").focus();
  await frame();
  expect(focused()).toBe("Note");
});

it("Edit puts the focus in the first field before the next frame", () => {
  const boxes = vi
    .spyOn(Element.prototype, "getBoundingClientRect")
    .mockReturnValue({ top: 10, bottom: 40 } as DOMRect);
  render(<Form first="unless typing" />);
  expect(focused()).toBe("Name");
  boxes.mockRestore();
});

it("with no field in sight it is still the first one, never the form", async () => {
  const boxes = vi
    .spyOn(Element.prototype, "getBoundingClientRect")
    .mockReturnValue({ top: -80, bottom: -50 } as DOMRect);
  render(<Form first="unless typing" />);
  await frame();
  expect(focused()).toBe("Name");
  boxes.mockRestore();
});

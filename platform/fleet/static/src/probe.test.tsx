import { render, screen } from "@testing-library/react";
import { createElement } from "react";
import { expect, it } from "vitest";
import { Probe } from "./probe";

it("a browser file outside web/ resolves react and web/src", () => {
  render(createElement(Probe));
  expect(screen.getByText(/^\d+$/)).toBeTruthy();
});

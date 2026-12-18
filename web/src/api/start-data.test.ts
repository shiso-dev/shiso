import { expect, it } from "vitest";
import { parseStartData } from "./start-data";
import { startData } from "../test-data";

it("reads escaped server data as text", () => {
  const element = document.createElement("script");
  element.textContent = JSON.stringify(startData);
  expect(parseStartData(element)).toEqual(startData);
});
it.each([
  null,
  {},
  { ...startData, csrf_token: "" },
  { ...startData, navigation: { hash: "invalid", apps: [{}] } },
  { ...startData, navigation: null },
  {
    ...startData,
    navigation: {
      hash: "bad",
      apps: [
        {
          key: "x",
          label: "X",
          items: [{ key: "x", label: "X", route: "//example.com" }],
        },
      ],
    },
  },
])("rejects missing or malformed start data: %j", (data) => {
  const element = document.createElement("script");
  element.textContent = JSON.stringify(data);
  expect(() => parseStartData(element)).toThrow();
});

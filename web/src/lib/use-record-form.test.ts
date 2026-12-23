import { expect, it } from "vitest";
import { savedValues } from "./use-record-form";
import type { ViewNode } from "./view-types";

const input = (field: string, type: string) =>
  ({
    type: "field",
    key: field,
    label: field,
    field,
    input: { type },
  }) as unknown as ViewNode;

it("leaves an empty password input out and sends everything else", () => {
  const nodes = [
    input("name", "text"),
    input("password", "password"),
    input("signing_secret", "password"),
    input("headers", "lines"),
  ];
  expect(
    savedValues(nodes, {
      name: "",
      password: "",
      signing_secret: "whsec_x",
      headers: [{ name: "X-Team", value: "" }],
    }),
  ).toEqual({
    name: "",
    signing_secret: "whsec_x",
    headers: [{ name: "X-Team", value: "" }],
  });
});

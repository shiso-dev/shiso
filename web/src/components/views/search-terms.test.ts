import { expect, it } from "vitest";
import { readTerms, writeTerms, type Term } from "./domain-facets";

const read = (values: Record<string, string | undefined>) =>
  readTerms(new URLSearchParams(JSON.parse(JSON.stringify(values))));

it("keeps one search as the address it was", () => {
  expect(writeTerms([["client", "acme"]])).toEqual({
    search: "acme",
    search_field: "client",
  });
  expect(writeTerms([["", "acme tr"]])).toEqual({
    search: "acme tr",
    search_field: undefined,
  });
  expect(writeTerms([])).toEqual({
    search: undefined,
    search_field: undefined,
  });
});

it("reads back several searches, one of all fields among them", () => {
  const terms: Term[] = [
    ["client", "a, b"],
    ["name", "prod"],
    ["", "x"],
  ];
  expect(read(writeTerms(terms))).toEqual(terms);
});

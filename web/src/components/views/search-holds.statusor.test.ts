import { expect, test } from "vitest";
import {
  filterTags,
  leftOfFavourite,
  toggledFilters,
  tornApart,
} from "./search-holds";

const FILTERS = [
  { key: "a", label: "A" },
  { key: "b", label: "B" },
  { key: "c", label: "C", group: 1 },
];

test("the filters of a group are one tag, two groups are two", () => {
  expect(filterTags(["a", "c", "b"], FILTERS).map((tag) => tag.label)).toEqual([
    "A or B",
    "C",
  ]);
});

test("beside a held filter of its group an added one takes a number", () => {
  const held = new Set(["filter:a"]);
  expect(toggledFilters(["a"], FILTERS, "b", held)).toEqual(["a", "b~1"]);
  expect(toggledFilters(["a"], FILTERS, "c", held)).toEqual(["a", "c"]);
  expect(toggledFilters(["a", "b~1"], FILTERS, "b", held)).toEqual(["a"]);
  expect(toggledFilters(["a", "c~1"], FILTERS, "b", held)).toEqual([
    "a",
    "c~1",
    "b~1",
  ]);
});

test("an old address whose one tag is half the favourite's tears it apart", () => {
  const address = (filter: string) =>
    leftOfFavourite(
      new URLSearchParams({ filter, favorite_holds: '{"filter":"a"}' }),
      [],
    );
  expect(tornApart(address("a,b"), ["a", "b"], FILTERS)).toBe(true);
  expect(tornApart(address("a,b~1"), ["a", "b~1"], FILTERS)).toBe(false);
  expect(tornApart(address("a,c"), ["a", "c"], FILTERS)).toBe(false);
  expect(tornApart(address("a,b"), ["a", "b"], [])).toBe(false);
});

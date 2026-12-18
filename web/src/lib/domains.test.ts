import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { evaluateDomain } from "./domains";

const cases: {
  name: string;
  domain: unknown;
  record: Record<string, unknown>;
  expected?: boolean;
  error?: boolean;
}[] = JSON.parse(readFileSync("../docs/design/domain-cases.json", "utf8"));

describe("shared Python/TypeScript domains", () => {
  it.each(cases)("$name", (test) => {
    if (test.error)
      expect(() => evaluateDomain(test.domain, test.record)).toThrow();
    else expect(evaluateDomain(test.domain, test.record)).toBe(test.expected);
  });
});

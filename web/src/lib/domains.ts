import { MAX_DOMAIN_DEPTH, MAX_DOMAIN_TOKENS } from "./limits";
// Shared display-condition syntax. Browser filters are separately allowlisted and typed on the server.
type Leaf = ["leaf", string, string, unknown];
type Tree =
  ["true"] | Leaf | ["!", Tree] | ["&", Tree, Tree] | ["|", Tree, Tree];
const operators = new Set([
  "=",
  "!=",
  ">",
  ">=",
  "<",
  "<=",
  "in",
  "not in",
  "ilike",
]);

export function parseDomain(domain: unknown): Tree {
  if (!Array.isArray(domain) || domain.length > MAX_DOMAIN_TOKENS)
    throw new Error(
      `A domain must be an array of at most ${MAX_DOMAIN_TOKENS} tokens.`,
    );
  const tokens: unknown[] = domain;
  let index = 0;
  function term(depth = 0): Tree {
    if (index >= tokens.length || depth > MAX_DOMAIN_DEPTH)
      throw new Error("Incomplete or excessively nested domain.");
    const token: unknown = tokens[index++];
    if (token === "&" || token === "|" || token === "!") {
      const first = term(depth + 1);
      return token === "!" ? [token, first] : [token, first, term(depth + 1)];
    }
    if (!Array.isArray(token) || token.length !== 3)
      throw new Error("Expected [field, operator, value].");
    const [name, operator, value] = token as unknown[];
    if (
      typeof name !== "string" ||
      !/^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*$/.test(name)
    )
      throw new Error("Invalid domain field.");
    if (typeof operator !== "string" || !operators.has(operator))
      throw new Error("Unsupported domain operator.");
    const compound = (item: unknown) =>
      item !== null && typeof item === "object";
    if (operator === "in" || operator === "not in") {
      if (!Array.isArray(value) || value.some(compound))
        throw new Error("Membership needs an array of scalar values.");
    } else if (
      compound(value) ||
      (operator === "ilike" && typeof value !== "string")
    ) {
      throw new Error("Invalid domain value.");
    }
    if (
      [">", ">=", "<", "<="].includes(operator) &&
      (value === null || typeof value === "boolean")
    )
      throw new Error("Comparison needs a number or string.");
    return ["leaf", name, operator, value];
  }
  let tree: Tree = ["true"];
  while (index < tokens.length) {
    const child = term();
    tree = tree[0] === "true" ? child : ["&", tree, child];
  }
  return tree;
}

export function evaluateDomain(
  domain: unknown,
  record: Record<string, unknown>,
): boolean {
  function visit(tree: Tree): boolean {
    if (tree[0] === "true") return true;
    if (tree[0] === "&") return visit(tree[1]) && visit(tree[2]);
    if (tree[0] === "|") return visit(tree[1]) || visit(tree[2]);
    if (tree[0] === "!") return !visit(tree[1]);
    const [, field, operator, right] = tree;
    const left = field
      .split(".")
      .reduce<unknown>(
        (value, key) =>
          value !== null && typeof value === "object" && !Array.isArray(value)
            ? ((value as Record<string, unknown>)[key] ?? null)
            : null,
        record,
      );
    if (operator === "=") return left === right;
    if (operator === "!=") return left !== right;
    if (operator === "in" || operator === "not in")
      return (right as unknown[]).includes(left) === (operator === "in");
    if (operator === "ilike")
      return (
        typeof left === "string" &&
        left.toLowerCase().includes((right as string).toLowerCase())
      );
    if (!(
      (typeof left === "number" && typeof right === "number") ||
      (typeof left === "string" && typeof right === "string")
    ))
      return false;
    if (operator === ">") return left > right;
    if (operator === ">=") return left >= right;
    if (operator === "<") return left < right;
    return left <= right;
  }
  return visit(parseDomain(domain));
}

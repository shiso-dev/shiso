export function lengthTokens<T extends string>(
  names: readonly T[],
): Record<T, number> {
  const style = getComputedStyle(document.documentElement);
  const rootSize = Number.parseFloat(style.fontSize) || 16;
  return Object.fromEntries(
    names.map((name) => {
      const value = style.getPropertyValue(name).trim();
      return [
        name,
        (Number.parseFloat(value) || 0) *
          (value.endsWith("rem") ? rootSize : 1),
      ];
    }),
  ) as Record<T, number>;
}

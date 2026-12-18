/** Change an existing class or object, like Odoo's `patch` (decision 0168). Write the extension
 * as an object literal and call the original with `super.method()`. Returns the unpatch, for
 * tests; undo stacked patches in reverse order. A class is patched through its prototype. */
export function patch(target: object, extension: object): () => void {
  const object =
    typeof target === "function"
      ? (target as { prototype: object }).prototype
      : target;
  const keys = Reflect.ownKeys(extension);
  const before = keys.map(
    (key) => [key, Object.getOwnPropertyDescriptor(object, key)] as const,
  );
  // `super` in the extension's methods reaches the original through this prototype; an original
  // the target only inherits is found through the prototype chain behind it.
  const originals = Object.create(Object.getPrototypeOf(object));
  for (const [key, descriptor] of before)
    if (descriptor) Object.defineProperty(originals, key, descriptor);
  Object.setPrototypeOf(extension, originals);
  for (const key of keys)
    Object.defineProperty(
      object,
      key,
      Object.getOwnPropertyDescriptor(extension, key)!,
    );
  return () => {
    for (const [key, descriptor] of before)
      if (descriptor) Object.defineProperty(object, key, descriptor);
      else Reflect.deleteProperty(object, key);
  };
}

import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

export function rawPixels(css) {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, (comment) =>
    comment.replace(/[^\n]/g, " "),
  );
  const errors = [];
  const checked = new Set();
  for (const declaration of source.matchAll(
    /([\w-]+)\s*:\s*([^;{}]+)(?=[;}])/g,
  )) {
    const [, property, value] = declaration;
    for (const pixel of value.matchAll(/-?(?:\d*\.)?\d+px\b/gi)) {
      checked.add(
        declaration.index +
          declaration[0].indexOf(value, declaration[0].indexOf(":") + 1) +
          pixel.index,
      );
      if (["outline", "outline-width", "outline-offset"].includes(property))
        continue;
      if (
        /^border(?:-(?:(?:block|inline)(?:-(?:start|end))?|top|right|bottom|left))?(?:-width)?$/.test(
          property,
        ) &&
        pixel[0] === "1px"
      )
        continue;
      errors.push({
        line: source.slice(0, declaration.index).split("\n").length,
        property,
        value: pixel[0],
      });
    }
  }
  for (const pixel of source.matchAll(/-?(?:\d*\.)?\d+px\b/gi)) {
    if (!checked.has(pixel.index))
      errors.push({
        line: source.slice(0, pixel.index).split("\n").length,
        property: "CSS rule",
        value: pixel[0],
      });
  }
  return errors;
}
function files(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? files(path.join(directory, entry.name))
      : entry.name.endsWith(".module.css")
        ? [path.join(directory, entry.name)]
        : [],
  );
}
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const root = fileURLToPath(new URL("../src/components/", import.meta.url));
  const errors = files(root).flatMap((file) =>
    rawPixels(readFileSync(file, "utf8")).map(
      (error) =>
        `${path.relative(process.cwd(), file)}:${error.line}: use a token for ${error.property}: ${error.value}`,
    ),
  );
  if (errors.length) {
    process.stderr.write(errors.join("\n") + "\n");
    process.exitCode = 1;
  }
}

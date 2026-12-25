import { readdirSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import hooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

const restricted = (regex) => ({
  regex,
  message: "Keep imports within the api → lib → components → features layers.",
});
const importRules = (regexes) => ({
  "no-restricted-imports": ["error", { patterns: regexes.map(restricted) }],
  "no-restricted-syntax": [
    "error",
    ...regexes.map((regex) => ({
      selector: `ImportExpression[source.value=/${regex.replaceAll("/", "\\/")}/]`,
      message:
        "Lazy imports must respect the same layer and feature boundaries.",
    })),
    {
      selector: 'ImportExpression[source.type!="Literal"]',
      message: "Use literal import paths so layer boundaries can be checked.",
    },
    {
      selector:
        'CallExpression[callee.name="lazy"][arguments.0.callee.name!="later"]',
      message:
        "A part drawn inside a page loads through lazy(later(…)): a lost connection must not take the page.",
    },
  ],
});
const featureNames = readdirSync(new URL("./src/features", import.meta.url), {
  withFileTypes: true,
})
  .filter((entry) => entry.isDirectory())
  .map((entry) => entry.name);

// Shared with platform/eslint.config.js, which lints the browser files modules keep in
// platform/<module>/static/src (ESLint looks for a config above each file).
export const base = [
  { ignores: ["dist/**", "node_modules/**", "src/api/schema.d.ts"] },
  ...tseslint.configs.recommended,
  // The two classic hook rules; the compiler rules of the plugin's recommended set are off.
  {
    plugins: { "react-hooks": hooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "error",
    },
  },
];

export default [
  ...base,
  ...[
    ["api", "lib|components|features"],
    ["lib", "components|features"],
    ["components", "features"],
  ].map(([layer, forbidden]) => ({
    files: [`src/${layer}/**/*.{ts,tsx}`],
    rules: importRules([`(^|/)(${forbidden})(/|$)`]),
  })),
  ...featureNames.flatMap((name) => {
    const own = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const others = featureNames
      .filter((other) => other !== name)
      .map((other) => other.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const root = fileURLToPath(
      new URL(`./src/features/${name}`, import.meta.url),
    );
    const folders = [
      "",
      ...readdirSync(root, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isDirectory())
        .map((entry) =>
          relative(root, join(entry.parentPath, entry.name))
            .split(sep)
            .join("/"),
        ),
    ];
    return folders.map((folder) => {
      const parents = folder ? folder.split("/").length + 1 : 1;
      return {
        files: [`src/features/${name}/${folder ? `${folder}/` : ""}*.{ts,tsx}`],
        rules: importRules([
          `(^|/)features/(?!${own}(/|$))`,
          ...(others.length
            ? [`^(\\.\\./){${parents}}(${others.join("|")})(/|$)`]
            : []),
        ]),
      };
    });
  }),
];

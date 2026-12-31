import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
// @ts-expect-error plain .mjs, also read by a test
import { browserChanges, scan } from "./scripts/widgets.mjs";

const { dependencies, devDependencies } = JSON.parse(
  readFileSync(new URL("./package.json", import.meta.url), "utf8"),
);
const repoRoot = fileURLToPath(new URL("..", import.meta.url));
const srcRoot = fileURLToPath(new URL("./src/", import.meta.url));

// react-aria carries its own texts in 34 languages and SHISO speaks one. An import of any other
// language file gets the empty module, as react-aria's optimize-locales-plugin does (not installed).
export const otherLanguages =
  /^\.{1,2}\/(?:\.\.\/)*intl\/(?:[^/]+\/)?(?!en-US\.)[a-z]{2}-[A-Z]{2}\.mjs$/;

// Lists each emitted chunk's web/src modules in dist/.vite/chunk-modules.json, so the test map
// (platform/tests/testmap.py) can turn the chunks a browser loaded into source files.
// It adds one asset and changes no emitted JavaScript.
const chunkModules = {
  name: "shiso-chunk-modules",
  generateBundle(
    _options: unknown,
    bundle: Record<string, { type: string; moduleIds?: string[] }>,
  ) {
    const modules: Record<string, string[]> = {};
    for (const [file, chunk] of Object.entries(bundle)) {
      if (chunk.type !== "chunk") continue;
      modules[file] = (chunk.moduleIds ?? [])
        .map((id) => id.split("?")[0])
        .filter((id) => id.startsWith(srcRoot))
        .map((id) => id.slice(repoRoot.length));
    }
    (this as unknown as { emitFile(f: object): void }).emitFile({
      type: "asset",
      fileName: ".vite/chunk-modules.json",
      source: JSON.stringify(modules, null, 1),
    });
  },
};

// The browser files the installed modules list in their manifest `assets`, written by
// `manage.py build_assets` (decision 0168). No file, or an empty list, builds what the build made
// before modules could add browser code.
const assets: { entries: string[]; modules: Record<string, string[]> } =
  (() => {
    const file =
      process.env.SHISO_ASSETS_LIST ??
      fileURLToPath(new URL("./.shiso/assets.json", import.meta.url));
    return existsSync(file)
      ? JSON.parse(readFileSync(file, "utf8"))
      : { entries: [], modules: {} };
  })();
const assetEntries = assets.entries;

const sourceFiles = (dir: string): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory()
      ? sourceFiles(path.join(dir, e.name))
      : /\.tsx?$/.test(e.name) && !/\.test\./.test(e.name)
        ? [path.join(dir, e.name)]
        : [],
  );

// One extra script, loaded with the app, that imports every module's browser files; and
// dist/widgets.json, every field and view widget name and icon name found in the core source and those files.
const moduleAssets = {
  name: "shiso-module-assets",
  resolveId(id: string) {
    return id === "/shiso-assets.js" ? "\0shiso-assets" : undefined;
  },
  load(id: string) {
    return id === "\0shiso-assets"
      ? assetEntries.map((file) => `import ${JSON.stringify(file)};`).join("\n")
      : undefined;
  },
  // "pre": runs before Vite reads the page's scripts, so the extra script is bundled
  transformIndexHtml: {
    order: "pre" as const,
    handler() {
      return assetEntries.length
        ? [
            {
              tag: "script",
              attrs: { type: "module", src: "/shiso-assets.js" },
              injectTo: "head" as const,
            },
          ]
        : [];
    },
  },
  generateBundle(this: { emitFile(f: object): void }) {
    const files = [
      ...sourceFiles(srcRoot),
      ...assetEntries.filter((f) => /\.[jt]sx?$/.test(f)),
    ];
    this.emitFile({
      type: "asset",
      fileName: "widgets.json",
      source: JSON.stringify(
        scan(files.map((f) => readFileSync(f, "utf8"))),
        null,
        1,
      ),
    });
    // What each module adds and patches, for the Modules screen (`base/modules/changes.py`).
    const js = (list: string[]) => list.filter((f) => /\.[jt]sx?$/.test(f));
    this.emitFile({
      type: "asset",
      fileName: "browser-changes.json",
      source: JSON.stringify(
        browserChanges(
          Object.fromEntries(
            Object.entries(assets.modules ?? {}).map(([name, list]) => [
              name,
              js(list).map((f) => readFileSync(f, "utf8")),
            ]),
          ),
        ),
        null,
        1,
      ),
    });
  },
};

export default defineConfig({
  base: "/static/web/",
  plugins: [react(), chunkModules, moduleAssets],
  resolve: {
    alias: [
      { find: "@", replacement: srcRoot.slice(0, -1) },
      {
        find: otherLanguages,
        replacement: `${srcRoot}lib/no-language.ts`,
      },
    ],
    // Module browser files live outside web/, where Node finds no node_modules above them.
    dedupe: Object.keys({ ...dependencies, ...devDependencies }),
  },
  server: { fs: { allow: [".."] } },
  test: {
    testTimeout: 10_000,
    include: [
      "eslint.config.test.js",
      "src/**/*.test.{ts,tsx}",
      "../platform/*/static/src/**/*.test.{ts,tsx}",
    ],
    maxWorkers: 4,
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
  },
});

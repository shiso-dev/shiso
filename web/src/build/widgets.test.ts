import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  browserChanges,
  findPatches,
  findWidgets,
  scan,
  // @ts-expect-error plain .mjs shared with vite.config.ts
} from "../../scripts/widgets.mjs";

const src = path.resolve(__dirname, "..");
const files = (dir: string): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory()
      ? files(path.join(dir, e.name))
      : /\.tsx?$/.test(e.name) && !/\.test\./.test(e.name)
        ? [path.join(dir, e.name)]
        : [],
  );

describe("widgets.json content", () => {
  it("lists the field and view widgets registered in the source", () => {
    const found = findWidgets(
      files(src).map((f) => readFileSync(f, "utf8")),
    ) as { fields: string[]; view_widgets: string[] };
    expect(found.fields).toEqual(
      expect.arrayContaining([
        "text",
        "status",
        "attention_state",
        "capabilities",
      ]),
    );
    expect(found.fields).toEqual([...found.fields].sort());
  });

  it("reads a module's own registrations", () => {
    const found = findWidgets([
      'registry.category("fields").add("badge", Badge);\nregistry.category("view_widgets").add("gauge", G);',
    ]);
    expect(found).toEqual({ fields: ["badge"], view_widgets: ["gauge"] });
  });

  it("reads the targets of patch() calls", () => {
    expect(
      findPatches([
        'patch(FormView.prototype, {});\npatch(signIn, {});\npatch(pick(), {});\napi.patch("/x");',
      ]),
    ).toEqual(["FormView", "signIn", null]);
  });

  it("lists, per module, what its files register in any registry and patch", () => {
    expect(
      browserChanges({
        shop: [
          'registry.category("fields").add("badge", B);\nfields.add("tag", T);\nregistry.category("systray").add("clock", C);\npatch(signIn, {});\npatch(pick(), {});',
        ],
        empty: ["export {};"],
      }),
    ).toEqual({
      shop: {
        registrations: {
          fields: ["badge", "tag"],
          systray: ["clock"],
          view_widgets: [],
        },
        patches: ["signIn", null],
      },
      empty: { registrations: { fields: [], view_widgets: [] }, patches: [] },
    });
  });

  // The server reads this file when no build exists (development, tests); `SHISO_WRITE_WIDGETS=1`
  // rewrites it. With a build, the server reads dist/widgets.json, which also has add-on names.
  it("matches the committed list the server falls back to", () => {
    const file = path.resolve(__dirname, "../../widgets.generated.json");
    const found = JSON.stringify(
      scan(files(src).map((f) => readFileSync(f, "utf8"))),
      null,
      2,
    );
    if (process.env.SHISO_WRITE_WIDGETS) writeFileSync(file, found + "\n");
    expect(readFileSync(file, "utf8").trim()).toBe(found);
  });
});

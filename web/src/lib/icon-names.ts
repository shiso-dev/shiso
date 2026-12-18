/** The Lucide icon for each stage and each kind of thing SHISO shows (decision 0130). These
 * names are a contract: the server declarations (XML views and records) refer to them by name, so
 * change a name here only together with the declarations. Every value is a key of `ICONS` in
 * components/views/Icon.tsx. */
export const STAGE_ICONS = {
  production: "globe",
  staging: "flask-conical",
  development: "code-xml",
} as const;

export const KIND_ICONS = {
  runtime: "box", // an Odoo service
  postgres_server: "cylinder", // a PostgreSQL server
  route: "network", // a web proxy route
  found: "radar", // something a scan found and nobody adopted yet
  database: "database",
  filestore: "folder", // the files of an Odoo database
} as const;

export type IconName =
  | (typeof STAGE_ICONS)[keyof typeof STAGE_ICONS]
  | (typeof KIND_ICONS)[keyof typeof KIND_ICONS];

/** The generic model routes (decision 0154). A model's `endpoint` is its list route and ends in a
 * slash (`/api/v1/models/tenancy.client/`); a record and its actions hang off it. */
export const modelRoute = (model: string) => `/api/v1/models/${model}/`;

const base = (endpoint: string) => endpoint.replace(/\/?$/, "/");

/** One record: `<endpoint><id>`; with `action`, `<endpoint><id>/actions/<action>`. */
export const recordPath = (
  endpoint: string,
  id: string | number,
  action?: string,
) => `${base(endpoint)}${id}${action ? `/actions/${action}` : ""}`;

/** The chatter of one record (`platform/mail/controllers/mail.py`). */
export const threadPath = (model: string, id: string | number) =>
  `/api/v1/mail/threads/${model.toLowerCase()}/${id}/`;

/** A list-level action: `<endpoint>actions/<action>`. */
export const listActionPath = (endpoint: string, action: string) =>
  `${base(endpoint)}actions/${action}`;

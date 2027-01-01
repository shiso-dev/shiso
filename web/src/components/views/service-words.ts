/** "restart" of `request_restart` and of `core.service.restart`, with a capital: "Restart". */
export function verbWord(name: string): string {
  const verb = name.replace(/^.*[._]/, "");
  return verb.charAt(0).toUpperCase() + verb.slice(1);
}

const DOING: Record<string, string> = {
  Restart: "Restarting",
  Start: "Starting",
  Stop: "Stopping",
};
const STARTED = new Set(["running", "canceling", "verifying"]);

export const clock = (value: string) =>
  new Date(value).toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  });

/** "Stop queued", "Stopping since 14:02", "Restart waits for approval": the page's line about an
 * operation under way. */
export function serviceWord(operation: Record<string, unknown>): string {
  const verb = verbWord(String(operation.action_type));
  const state = String(operation.state);
  if (state === "waiting_for_approval") return `${verb} waits for approval`;
  return STARTED.has(state)
    ? `${DOING[verb]} since ${clock(String(operation.updated_at))}`
    : `${verb} queued`;
}

/** The sentence cut at each whole name, the names among the parts: "prod" is not one inside
 * "odoo-prod.service". */
export function splitOnNames(sentence: string, names: string[]): string[] {
  if (!names.length) return [sentence];
  const any = [...names]
    .sort((a, b) => b.length - a.length)
    .map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .join("|");
  return sentence.split(new RegExp(`(?<![\\w.-])(${any})(?![\\w-]|\\.\\w)`));
}

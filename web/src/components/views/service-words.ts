/** "restart" of `request_restart` and of `core.service.restart`, with a capital: "Restart". */
export function verbWord(name: string): string {
  const verb = name.replace(/^.*[._]/, "");
  return verb.charAt(0).toUpperCase() + verb.slice(1);
}

const HOW: Record<string, string> = {
  waiting_for_approval: "waiting for approval",
  running: "running",
  canceling: "running",
  verifying: "running",
};

/** "Restart: running", the words of the page's line about an operation. */
export const serviceWord = (operation: Record<string, unknown>) =>
  `${verbWord(String(operation.action_type))}: ${HOW[String(operation.state)] ?? "waiting to start"}`;

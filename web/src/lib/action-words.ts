/** The words of a confirmed action, in one place (M06-5 security review 3, findings 10 and 13).
 * The built-in verbs keep their old wording: "Deactivate Ada?" and "Ada was deactivated.". Any
 * other action is a real question and a real sentence, built from the button's own label:
 * "Remove next secret?" and "Next secret removed.", with the record's name in the dialog's text. */

/** What "Urgent and mine" of Attention holds: the tooltip of its number and of its chip. */
export const MINE_HINT = "Urgent, or waiting for your approval";

const BUILT_IN = new Set([
  "deactivate",
  "reactivate",
  "archive",
  "unarchive",
  "delete",
  "revoke",
]);
const IRREGULAR: Record<string, string> = {
  reset: "reset",
  set: "set",
  sign: "signed",
};
const PARTICLES = new Set([
  "in",
  "out",
  "off",
  "on",
  "up",
  "down",
  "again",
  "as",
]);

function past(verb: string): string {
  const word = verb.toLowerCase();
  if (word in IRREGULAR) return IRREGULAR[word];
  if (word.endsWith("e")) return `${word}d`;
  return /[^aeiou]y$/.test(word) ? `${word.slice(0, -1)}ied` : `${word}ed`;
}

const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

export function builtIn(verb: string): boolean {
  return BUILT_IN.has(verb);
}

export interface ActionWords {
  title: string;
  toast: string;
  /** The record's name as a line of its own in the dialog, or blank when the title has it. */
  subject: string;
}

export function actionWords(
  verb: string,
  label: string,
  name: string,
): ActionWords {
  if (builtIn(verb))
    return {
      title: `${label} ${name}?`,
      toast: `${name} was ${verb}d.`,
      subject: "",
    };
  const [first, ...words] = label.trim().split(/\s+/);
  // "Accept this change" is said afterwards as "Change accepted."
  const rest = words[0] === "this" ? words.slice(1) : words;
  const phrasal = rest.length > 0 && PARTICLES.has(rest[0].toLowerCase());
  const said = past(first);
  const toast =
    rest.length === 0
      ? `${capital(said)}.`
      : phrasal
        ? `${capital(said)} ${rest.join(" ").toLowerCase()}.`
        : `${capital(rest.join(" ").toLowerCase())} ${said}.`;
  return { title: `${label.trim()}?`, toast, subject: name };
}

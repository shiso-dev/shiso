import { Pending } from "../../components/views/KeptHeight";
import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from "react";
import { ApiError, readWithBody } from "../../api/client";
import { EmptyState } from "../../components/views/EmptyState";
import { ErrorNotice } from "../../components/views/ErrorNotice";
import {
  fields,
  object,
  text,
  type FieldProps,
} from "../../components/views/Fields";
import { domainFields } from "../../components/views/domain-facets";
import { ListToolbar } from "../../components/views/ListToolbar";
import { Button } from "../../components/ui/Button";
import views from "../../components/views/Views.module.css";
import { routeError } from "../../lib/error-routing";
import { RecordLink } from "../../components/views/RecordLink";
import { formErrors } from "../../lib/form-errors";
import { useServices } from "../../lib/services";
import type { RecordData, ViewNode } from "../../lib/view-types";
import { logQuery } from "./log-query";
import styles from "./LogsPanel.module.css";

const SEVERITIES = ["debug", "info", "warning", "error", "critical"];
const API = "/api/v1/monitoring/logs/";
const LIMIT = 500; // the first view and every search: the newest lines up to this many
const TAIL_POLL_MS = 2000;
const TAIL_IDLE_MS = 10 * 60 * 1000;
const MAX_SHOWN = 5000; // the tail keeps the newest lines the browser shows

interface Line {
  at?: number;
  severity: string;
  text: string;
}
interface Answer {
  state: string;
  lines?: Line[];
  cursor?: string;
  oldest?: number;
  at_start?: boolean;
  truncated?: boolean;
  scan_limit_hit?: boolean;
  time_limit_hit?: boolean;
  rotated?: boolean;
  shown_since?: number;
  setup?: string;
  message?: string;
}

function when(at?: number) {
  return at ? new Date(at).toISOString().replace("T", " ").slice(0, 19) : "";
}

function readable(problem: unknown) {
  return problem instanceof ApiError && object(problem.detail).message
    ? new Error(text(object(problem.detail).message))
    : problem instanceof Error
      ? problem
      : new Error("Could not read logs.");
}

// what the search bar holds: the text, the expression and the time
const SEARCH_FIELDS = new Set(["text", "regex", "since"]);

/** The reason a search was refused, for the search bar; empty for any other failure. */
function searchProblem(problem: unknown) {
  if (routeError(problem, { fields: true }) !== "fields") return "";
  const { fields } = formErrors((problem as ApiError).detail, SEARCH_FIELDS);
  return Object.values(fields).flat().join(" ");
}

const LEVEL = /^(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\b/;

/** One log record: a traceback folds under its first line. The text is data: React escapes it.
 * The level is shown once, coloured: the one the line starts with, or else the line's own. */
function Record({ line }: { line: Line }) {
  const [first, ...rest] = line.text.split("\n");
  const word = LEVEL.exec(first)?.[0];
  const head = (
    <>
      <span className={styles.level} data-level={line.severity}>
        {word ?? line.severity.toUpperCase()}
      </span>
      {word ? first.slice(word.length) : ` ${first}`}
    </>
  );
  return (
    <li className={styles.line}>
      <span className={styles.time}>{when(line.at)}</span>
      {rest.length === 0 ? (
        <span className={styles.message}>{head}</span>
      ) : (
        <details className={styles.message}>
          <summary>{head}</summary>
          {rest.join("\n")}
        </details>
      )}
    </li>
  );
}

const choice = (value: string, label = value) => ({ value, label });
const filterField = (
  key: string,
  label: string,
  type: "string" | "datetime",
  operators: string[],
  choices: { value: string; label: string }[] = [],
) => ({
  key,
  label,
  type,
  operators,
  nullable: false,
  choices,
  suggestions: [],
});

/** The logs of the same server that have a page of their own which this person may open. */
function OtherLogs({ links }: { links: Record<string, unknown>[] }) {
  if (links.length === 0) return null;
  return (
    <p className={styles.others}>
      Also on this server:
      {links.map((link) => (
        <RecordLink
          key={text(link.to)}
          to={text(link.to)}
          label={text(link.label)}
        />
      ))}
    </p>
  );
}

/** The Logs tab of an environment or a resource, and the log of a server's agent: the shared search bar (source, severity and time
 * as filters, text and regular expression as search), a live tail that polls with the cursor,
 * and export. Lines are read on demand and kept only in this page. */
function LogsPanel({ value }: FieldProps) {
  const token = useServices().startData.csrf_token;
  const panel = object(value);
  const subject = text(panel.subject);
  const sources = useMemo(
    () =>
      (Array.isArray(panel.sources) ? panel.sources.map(object) : []) as {
        key: string;
        label: string;
      }[],
    [panel.sources],
  );
  const node: ViewNode = useMemo(
    () => ({
      type: "list",
      key: "logs",
      label: "Logs",
      search_options: [
        { key: "regex", label: "Regular expression", in_box: true },
      ],
      filter_options: [
        filterField(
          "source",
          "Source",
          "string",
          ["="],
          sources.map((s) => choice(s.key, s.label)),
        ),
        filterField(
          "severity",
          "Severity",
          "string",
          ["="],
          SEVERITIES.map((s) => choice(s, `${s} and above`)),
        ),
        filterField("at", "Time", "datetime", [">=", "<="]),
      ],
    }),
    [sources],
  );
  const [params, setParams] = useState(() => new URLSearchParams());
  const [tail, setTail] = useState(false);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [failure, setFailure] = useState<{
    error: Error;
    retry: () => unknown;
  } | null>(null);
  const cursor = useRef("");
  const touched = useRef(Date.now());
  const out = useRef(0); // answers still to come: the live tail waits for them
  const search = useRef(0); // the newest one: a later answer to an older one is dropped
  const query = useCallback(
    (): Record<string, string> => ({
      subject,
      limit: String(LIMIT),
      ...logQuery(params, sources[0]?.key ?? "", Math.floor(Date.now() / 1000)),
    }),
    [subject, params, sources],
  );

  const load = useCallback(
    async (following: boolean) => {
      if (!following) search.current++;
      const mine = search.current;
      const from = following ? cursor.current : "";
      out.current++;
      try {
        const response = await readWithBody(
          API,
          token,
          {
            ...query(),
            ...(from ? { cursor: from } : {}),
          },
          following,
        );
        const data = (await response.json()) as Answer;
        if (mine !== search.current) return;
        setFailure(null);
        // the live tail is not told again since when the log is shown
        setAnswer((old) =>
          from ? { ...data, shown_since: old?.shown_since } : data,
        );
        if (data.cursor) cursor.current = data.cursor;
        const fresh = data.lines ?? [];
        setLines((old) =>
          from && !data.rotated ? [...old, ...fresh].slice(-MAX_SHOWN) : fresh,
        );
      } catch (problem) {
        if (mine !== search.current) return;
        setFailure({
          error: readable(problem),
          retry: () => load(false),
        });
        setTail(false);
      } finally {
        out.current--;
      }
    },
    [query, token],
  );
  const save = async () => {
    try {
      const response = await readWithBody(`${API}export/`, token, query());
      const { saveFile } = await import("../../components/views/export-csv");
      await saveFile(response, "logs.txt");
      setFailure(null);
    } catch (problem) {
      setFailure({ error: readable(problem), retry: () => save() });
    }
  };

  // The first view, and every change of the search bar, reads at once. Not a refresh of the record.
  const read = useEffectEvent(() => {
    if (sources.length) void load(false);
  });
  useEffect(() => {
    cursor.current = "";
    touched.current = Date.now();
    read();
  }, [params]);

  useEffect(() => {
    if (!tail) return;
    const timer = setInterval(() => {
      if (Date.now() - touched.current > TAIL_IDLE_MS) setTail(false);
      else if (out.current === 0) void load(true);
    }, TAIL_POLL_MS);
    return () => clearInterval(timer); // closes with the tab
  }, [tail, load]);

  const others = (
    <OtherLogs
      links={Array.isArray(panel.links) ? panel.links.map(object) : []}
    />
  );
  if (sources.length === 0)
    return (
      <>
        {others}
        <EmptyState>
          No logs to show here. Until SHISO knows for certain which environments
          a log belongs to, only administrators can read it.
        </EmptyState>
      </>
    );
  const change = (values: Record<string, string | undefined>) =>
    setParams((old) => {
      const next = new URLSearchParams(old);
      for (const [key, item] of Object.entries(values))
        if (item === undefined) next.delete(key);
        else next.set(key, item);
      return next;
    });
  const searchError = failure ? searchProblem(failure.error) : "";
  const chosen = query();
  const label = (key: string) =>
    sources.find((s) => s.key === key)?.label ?? key;
  const nothing = answer?.state === "ok" && lines.length === 0;
  const unread =
    answer?.scan_limit_hit ||
    answer?.time_limit_hit ||
    (nothing && answer.truncated);
  const named = domainFields(params.get("domain"));
  const defaults = [
    ...(named.includes("source") ? [] : [`Source: ${label(chosen.source)}`]),
    ...(named.includes("at") ? [] : ["Time: last 24 hours"]),
  ];
  return (
    <div
      className={styles.panel}
      onPointerDown={() => (touched.current = Date.now())}
    >
      <div className={views.card} data-bare="">
        <ListToolbar
          defaults={defaults}
          searchError={searchError}
          label="Logs"
          filters={[]}
          node={node}
          params={params}
          page={{
            count: lines.length,
            results: lines as unknown as RecordData[],
            next: null,
            previous: null,
          }}
          start={0}
          change={change}
          step={() => undefined}
          viewChoice={
            <>
              <Button
                icon="activity"
                aria-pressed={tail}
                onPress={() => {
                  touched.current = Date.now();
                  setTail(!tail);
                }}
              >
                Live tail
              </Button>
              <Button kind="link" onPress={() => void save()}>
                Export
              </Button>
            </>
          }
        />
      </div>
      {others}
      {text(panel.notice) && (
        <p className={styles.note}>{text(panel.notice)}</p>
      )}
      {failure && !searchError && (
        <ErrorNotice error={failure.error} retry={failure.retry} />
      )}
      {!answer && !failure && <Pending />}
      {answer?.state === "setup_needed" && (
        <p role="alert">Setup needed. {answer.setup}</p>
      )}
      {answer?.state === "unavailable" && <p role="alert">{answer.message}</p>}
      {answer?.rotated && (
        <p className={styles.note}>
          The log was rotated: older lines are gone.
        </p>
      )}
      {answer?.shown_since && (
        <p className={styles.note}>
          Only administrators see lines before {when(answer.shown_since)} UTC.
        </p>
      )}
      {answer?.at_start && answer.oldest ? (
        <p className={styles.note}>
          This host keeps logs back to {when(answer.oldest * 1000)} UTC.
        </p>
      ) : null}
      {unread && (
        <p className={styles.note}>
          Not every line was read. Narrow the time range to search further.
        </p>
      )}
      {nothing && !unread && <EmptyState match>No lines match.</EmptyState>}
      <ul className={styles.lines}>
        {lines.map((line, i) => (
          <Record key={i} line={line} />
        ))}
      </ul>
      {answer?.truncated && !nothing && (
        <p className={styles.note}>
          More lines match than are shown; narrow the search.
        </p>
      )}
    </div>
  );
}

fields.add("logs_panel", (props) =>
  props.value == null ? (
    <p className={views.muted}>No logs yet.</p>
  ) : (
    <LogsPanel {...props} />
  ),
);

import { useId } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "react-aria-components";
import { listQuery } from "../../lib/view-data";
import { useServices } from "../../lib/services";
import type {
  GroupPage,
  ListContext,
  RecordData,
  ViewNode,
} from "../../lib/view-types";
import { CollectionView } from "./CollectionView";
import type { ViewMetadata } from "../../lib/view-types";
import { ListPager } from "./ListPager";
import type { Selection } from "./Selection";
import { ErrorNotice } from "./ErrorNotice";
import { failedBefore, useToldFailure } from "./RequestState";
import { Icon } from "./Icon";
import { EmptyState } from "./EmptyState";
import styles from "./Views.module.css";

interface Props {
  card?: ViewMetadata["card"];
  view: "card" | "list";
  node: ViewNode;
  page: GroupPage;
  endpoint: string;
  route: string;
  params: URLSearchParams;
  change: (values: Record<string, string | undefined>) => void;
  open: (record: RecordData, pointer: boolean, context?: ListContext) => void;
  prefetch: (record: RecordData) => void;
  recordField?: string;
  columnControl?: React.ReactNode;
  selection?: Selection;
  filtered: boolean;
}

function Group({
  group,
  ...props
}: Omit<Props, "page"> & { group: GroupPage["groups"][number] }) {
  const {
    node,
    endpoint,
    route,
    params,
    change,
    open,
    prefetch,
    recordField,
    columnControl,
  } = props;
  const { startData } = useServices();
  const id = useId();
  const value = String(group.value);
  const rawExpanded = params.get("expanded") ?? "";
  let expanded: string[];
  try {
    expanded = rawExpanded.startsWith("[")
      ? JSON.parse(rawExpanded)
      : rawExpanded.split(",").filter(Boolean);
  } catch {
    expanded = [];
  }
  const isExpanded = expanded.includes(value);
  const key = params.get("group_by")!;
  const query = new URLSearchParams(params);
  for (const parameter of [...query.keys()]) {
    if (
      ["expanded", "start", "cursor", "group_by"].includes(parameter) ||
      parameter.startsWith("group_")
    )
      query.delete(parameter);
  }
  if (group.domain) {
    const previous: unknown[] = JSON.parse(query.get("domain") ?? "[]");
    query.set(
      "domain",
      JSON.stringify(
        previous.length ? ["&", ...previous, ...group.domain] : group.domain,
      ),
    );
  } else query.set(key, value);
  const cursor = params.get(`group_cursor.${value}`);
  if (cursor) query.set("cursor", cursor);
  const start = Math.max(0, Number(params.get(`group_start.${value}`)) || 0);
  const search = `?${query}`;
  const page = useQuery({
    ...listQuery(endpoint, search),
    enabled: isExpanded,
    refetchInterval: false, // read again with the heads (`readGroups`)
  });
  const told = useToldFailure(page);
  return (
    <section className={styles.group}>
      <Button
        className={styles.groupHeading}
        aria-expanded={isExpanded}
        aria-controls={id}
        onPress={() =>
          change({
            expanded:
              JSON.stringify(
                isExpanded
                  ? expanded.filter((item) => item !== value)
                  : [...expanded, value],
              ) || undefined,
          })
        }
      >
        <Icon name={isExpanded ? "descending" : "next"} />
        {group.label} <span className={styles.muted}>({group.count})</span>
      </Button>
      {isExpanded && (
        <div id={id}>
          {told && (
            <ErrorNotice
              error={told.error}
              asking={failedBefore(told)}
              retry={() => told.refetch()}
            >
              {told.data
                ? "Could not refresh. Your last data is still shown."
                : "Could not load this group."}
            </ErrorNotice>
          )}
          {page.isPending
            ? null
            : page.data && (
                <>
                  <div className={styles.toolbar}>
                    <ListPager
                      page={page.data}
                      start={start}
                      size={Number(
                        params.get("page_size") ?? startData.page_size,
                      )}
                      label={`${group.label} pages`}
                      step={(link, nextStart) =>
                        change({
                          [`group_cursor.${value}`]:
                            new URL(
                              link,
                              window.location.origin,
                            ).searchParams.get("cursor") ?? undefined,
                          [`group_start.${value}`]: String(nextStart),
                        })
                      }
                    />
                  </div>
                  <CollectionView
                    card={props.card}
                    view={props.view}
                    columnControl={columnControl}
                    recordField={recordField}
                    node={{ ...node, label: `${node.label}: ${group.label}` }}
                    rows={page.data.results}
                    route={route}
                    ordering={params.get("ordering") ?? ""}
                    sort={(ordering) => change({ ordering })}
                    open={(record, pointer) =>
                      open(record, pointer, { page: page.data!, search, start })
                    }
                    prefetch={prefetch}
                    selection={props.selection}
                    filtered
                  />
                </>
              )}
        </div>
      )}
    </section>
  );
}

export default function GroupedList({ page, ...props }: Props) {
  return (
    <>
      {page.has_more && (
        <p role="status" className={styles.notice}>
          Showing the first 100 groups. Use search or filters to narrow the
          list.
        </p>
      )}
      {page.groups.length === 0 && (
        <EmptyState match={props.filtered} list={props.node} />
      )}
      {page.groups.map((group) => (
        <Group
          key={`${props.params.get("group_by")}:${group.value}`}
          group={group}
          {...props}
        />
      ))}
    </>
  );
}

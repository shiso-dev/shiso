import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Button,
  ComboBox,
  Input,
  ListBox,
  ListBoxItem,
} from "react-aria-components";
import { Popover } from "../ui/Popover";
import { Icon } from "./Icon";
import { readJSON } from "../../api/client";
import type { ListPage } from "../../lib/view-types";
import styles from "./Views.module.css";
import { PICKER_DEBOUNCE_MS } from "../../lib/limits";
import { recordPath } from "../../api/model-path";

export interface ReferencePickerProps {
  id: string;
  label: string;
  endpoint: string;
  /** Filters of that list which narrow what is offered. */
  only?: Record<string, string>;
  value: unknown;
  initialLabel?: string;
  required?: boolean;
  disabled?: boolean;
  describedBy?: string;
  invalid?: boolean;
  onChange: (value: string | number | null) => void;
}
interface Option {
  id: string;
  name: string;
}

export default function ReferencePicker({
  id,
  label,
  endpoint,
  only,
  value,
  initialLabel = "",
  required,
  disabled,
  describedBy,
  invalid,
  onChange,
}: ReferencePickerProps) {
  const [input, setInput] = useState(initialLabel);
  const [search, setSearch] = useState("");
  const selectedLabel = useRef(initialLabel);
  useEffect(() => {
    const timer = window.setTimeout(
      () => setSearch(input.trim()),
      PICKER_DEBOUNCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [input]);
  // A deep link such as /projects/new?client=3 carries the id only: name it through the same
  // scoped endpoint the picker searches, so the label is not blank until the user picks again.
  const named = useQuery({
    queryKey: ["reference-name", endpoint, String(value)],
    queryFn: () =>
      readJSON<{ name?: unknown }>(recordPath(endpoint, String(value))),
    enabled:
      value != null && !initialLabel && !selectedLabel.current && !disabled,
    retry: false,
  });
  useEffect(() => {
    const name = named.data?.name;
    if (typeof name === "string" && !selectedLabel.current) {
      selectedLabel.current = name;
      setInput(name);
    }
  }, [named.data]);
  const searching =
    value == null && search.length >= 2 && input.trim() === search;
  const query = useQuery({
    queryKey: ["reference", endpoint, search, only],
    queryFn: () =>
      readJSON<ListPage>(
        `${endpoint}?${new URLSearchParams({ ...only, search, page_size: "25" })}`,
      ),
    enabled: searching && !disabled,
    retry: false,
  });
  const rows =
    value != null
      ? [{ id: String(value), name: selectedLabel.current }]
      : searching
        ? (query.data?.results ?? []).map((row) => ({
            id: String(row.id),
            name: String(row.name ?? ""),
          }))
        : [];
  return (
    <>
      <ComboBox<Option>
        aria-label={label}
        items={rows}
        inputValue={input}
        selectedKey={value == null ? null : String(value)}
        isRequired={required}
        isDisabled={disabled}
        isInvalid={invalid}
        menuTrigger="input"
        allowsEmptyCollection
        allowsCustomValue
        defaultFilter={() => true}
        onInputChange={(next) => {
          setInput(next);
          if (next !== selectedLabel.current) onChange(null);
        }}
        onSelectionChange={(key) => {
          const row = rows.find((item) => item.id === key);
          if (!row) {
            onChange(null);
            return;
          }
          selectedLabel.current = row.name;
          setInput(row.name);
          onChange(row.id);
        }}
      >
        <span data-picker>
          <Input
            id={id}
            aria-describedby={describedBy}
            aria-invalid={invalid || undefined}
            autoComplete="off"
          />
          <Icon name="caret" />
        </span>
        <Popover className={styles.popover}>
          <ListBox<Option>
            aria-label={`${label} results`}
            className={styles.timeline}
            renderEmptyState={() => (
              <span className={styles.muted}>
                {input.trim().length < 2
                  ? "Type at least 2 characters."
                  : query.isFetching
                    ? "Searching…"
                    : query.isError
                      ? "Could not load choices."
                      : "No matches."}
              </span>
            )}
          >
            {(row) => (
              <ListBoxItem
                id={row.id}
                textValue={row.name}
                className={styles.menuItem}
              >
                {row.name}
              </ListBoxItem>
            )}
          </ListBox>
          {query.isError && searching && (
            <Button
              className={styles.button}
              onPress={() => void query.refetch()}
            >
              Try again
            </Button>
          )}
          <p role="status" className={styles.muted}>
            {value != null
              ? ""
              : input.trim().length < 2
                ? "Type at least 2 characters to search."
                : query.isFetching
                  ? "Searching…"
                  : query.isError
                    ? "Could not load choices. Try again."
                    : searching && query.data
                      ? `${query.data.count} matching ${label.toLowerCase()} choices. Showing up to 25.`
                      : ""}
          </p>
        </Popover>
      </ComboBox>
    </>
  );
}

import { useLayoutEffect, useRef, type ReactNode } from "react";
import {
  Button as AriaButton,
  ListBox,
  ListBoxItem,
  Select as AriaSelect,
  SelectValue,
  Text,
} from "react-aria-components";
import { Popover } from "./Popover";
import { Icon } from "../views/Icon";
import styles from "../views/Views.module.css";

export interface SelectOption {
  value: string;
  label: string;
  /** What the choice means: a second line under it in the list. */
  description?: string;
}

/** The one select (decision 0130): react-aria's Select drawn as a field, with a menu popover
 * that takes the menu shadow and the theme tokens, a tinted selected item with a tick, keyboard
 * and typeahead, and a position that stays inside the viewport. No native `<select>` is shown
 * anywhere in the app. An empty `value` shows the placeholder. */
export function Select({
  id,
  label,
  value,
  onChange,
  options,
  placeholder = "Choose",
  invalid = false,
  required = false,
  disabled = false,
  busy = false,
  describedBy,
  shown,
}: {
  /** The chosen value as the field draws it, when not its word in the list: a badge. */
  shown?: ReactNode;
  id?: string;
  /** The accessible name of the control and of its list. */
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  placeholder?: string;
  invalid?: boolean;
  required?: boolean;
  disabled?: boolean;
  /** Its options are still being read. */
  busy?: boolean;
  describedBy?: string;
}) {
  // react-aria's Button drops `aria-invalid`: a refused choice is marked like every refused field
  const button = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (invalid) button.current?.setAttribute("aria-invalid", "true");
    else button.current?.removeAttribute("aria-invalid");
  });
  return (
    <AriaSelect
      aria-label={label}
      selectedKey={value === "" ? null : value}
      onSelectionChange={(key) => onChange(key == null ? "" : String(key))}
      placeholder={placeholder}
      isInvalid={invalid}
      isRequired={required}
      isDisabled={disabled}
      className={styles.select}
    >
      <AriaButton
        id={id}
        className={styles.selectButton}
        aria-describedby={describedBy}
        ref={button}
        aria-busy={busy || undefined}
      >
        <SelectValue className={styles.selectValue}>{shown}</SelectValue>
        <Icon name="caret" />
      </AriaButton>
      <Popover className={`${styles.selectPopover} select-popover`}>
        <ListBox aria-label={`${label} choices`} className={styles.selectList}>
          {options.map((option) => (
            <ListBoxItem
              key={option.value}
              id={option.value}
              textValue={option.label}
              className={styles.selectItem}
            >
              {({ isSelected }) => (
                <>
                  <Text slot="label">{option.label}</Text>
                  <Text slot="description" data-i>
                    {option.description}
                  </Text>
                  {isSelected && <Icon name="check" />}
                </>
              )}
            </ListBoxItem>
          ))}
        </ListBox>
      </Popover>
    </AriaSelect>
  );
}

/** Several choices at once: an inline list with a tick on each chosen one (a popover cannot
 * hold a multiple choice that stays open). */
export function ChoiceList({
  id,
  label,
  value,
  onChange,
  options,
}: {
  id?: string;
  label: string;
  value: string[];
  onChange: (value: string[]) => void;
  options: SelectOption[];
}) {
  return (
    <ListBox
      id={id}
      aria-label={label}
      selectionMode="multiple"
      selectedKeys={new Set(value)}
      onSelectionChange={(keys) =>
        onChange(
          keys === "all" ? options.map((o) => o.value) : [...keys].map(String),
        )
      }
      className={styles.choiceList}
    >
      {options.map((option) => (
        <ListBoxItem
          key={option.value}
          id={option.value}
          textValue={option.label}
          className={styles.selectItem}
        >
          {({ isSelected }) => (
            <>
              <span>{option.label}</span>
              {isSelected && <Icon name="check" />}
            </>
          )}
        </ListBoxItem>
      ))}
    </ListBox>
  );
}

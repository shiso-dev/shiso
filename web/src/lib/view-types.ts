export interface RecordData {
  id: string | number;
  actions?: Record<
    string,
    { allowed: boolean; reason?: string; hidden?: boolean; quiet?: boolean }
  >;
  [field: string]: unknown;
}
/** A value as the server says it is shown: its word, colour and icon. */
export interface Look {
  label: string;
  tone: string;
  icon: string;
}
/** What the page in Settings says of a setting, on a field of a record's own value. */
export interface ValueInfo {
  default: string;
  default_text: string;
  minimum: number | null;
  maximum: number | null;
  warning: string;
  zero_word?: string;
  /** What decides over an own value here, said below one. */
  note?: string;
  /** A record above this one may hold the value that is inherited. */
  above?: boolean;
}
export interface ViewNode {
  setting?: ValueInfo;
  /** A list's plural noun, where its label does not make "No <label> yet." */
  items?: string;
  /** The whole sentence of an empty list, where "No <items> yet." reads badly. */
  empty?: string;
  /** The field that holds the address a list row opens, where it is not a page of the list. */
  route_field?: string;
  /** The keys a `detail_rows` value leaves out, separated by commas. */
  hide?: string;
  /** The labels of the field's choices and the looks of its values, both from the model. */
  labels?: Record<string, string>;
  looks?: Record<string, Look>;
  type: string;
  key: string;
  label: string;
  children?: ViewNode[];
  group_by?: { key: string; label: string; periods?: string[] }[];
  shared_filters?: boolean;
  /** A filter's group (0 where absent): those of one group mean "or". */
  group?: number;
  /** Row selection with one action for the selected rows (the list declares it). */
  bulk?: { key: string; label: string };
  filter_options?: FilterOption[];
  /** What the list's address can narrow it to: records, with the field that names each, or
   * (without an endpoint) a plain condition. */
  address_filters?: {
    key: string;
    label: string;
    endpoint?: string;
    title?: string;
  }[];
  /** `in_box`: a kind of search, not a field (a regular expression): it stays in the box. */
  search_options?: { key: string; label: string; in_box?: boolean }[];
  field?: string;
  widget?: string;
  ordering?: string;
  route?: string;
  reference_id?: string;
  target_filter?: string;
  /** A related list drawn as its list's table, and the field whose `rank` orders its rows. */
  table?: boolean;
  rank?: string;
  /** A related list's own endpoint, name and card, as this person may see them. */
  related?: {
    endpoint: string;
    label: string;
    /** The list's columns, for a `table`. */
    list?: ViewNode;
    /** This person is offered New on that list, so the tab has Add. */
    create?: boolean;
    card: {
      title: string;
      statuses: string;
      tag?: string;
      tag_widget?: string;
      time: string;
      time_label?: string;
      looks: Record<string, Look>;
    };
  };
  display_field?: string;
  open_action?: boolean;
  block?: boolean;
  title?: string;
  action?: string;
  kind?: string;
  stages?: string[];
  visible?: unknown[];
  /** A verb with a sentence in `confirm` asks first; a destructive one with a red button. */
  destructive?: boolean;
  /** No way back for this record: no Undo is offered. */
  final?: boolean;
  confirm?: string;
  /** The fields of the form that this question shows with it, separated by commas. */
  confirm_fields?: string;
  /** The dialog this button opens in place of acting at once. */
  dialog?:
    | "operation"
    | "module"
    | "history"
    | "allow_operations"
    | "server_setup"
    | "service";
  /** On a phone the header's button stands in the gear only. */
  phone_menu?: string;
  input?: InputSchema;
  columns?: {
    name: string;
    label: string;
    input: InputSchema;
    weight?: number;
  }[];
  weight?: number;
  phone_priority?: number;
  context?: string;
  title_context?: string;
  title_placeholder?: string;
  /** One plain sentence behind the label's help icon (decision 0130). */
  help?: string;
  /** The field of the record that holds this field's help. */
  help_field?: string;
  /** The field of the record that says how this one is typed in. */
  input_field?: string;
  /** A number that links to this tab of its record. */
  tab?: string;
  /** What a read-only field shows on a New form before the record exists. */
  start?: string;
  /** The word for one line of a lines input ("person"): "Add person". */
  singular?: string;
}
export interface FilterOption {
  key: string;
  label: string;
  type: "string" | "integer" | "number" | "datetime" | "uuid";
  operators: string[];
  nullable: boolean;
  max_length?: number;
  choices: { value: string | number; label: string }[];
  suggestions: { value: string; label: string }[];
  endpoint?: string;
}
export interface InputSchema {
  inputmode?: "numeric" | "email";
  type:
    | "text"
    | "password"
    | "number"
    | "datetime"
    | "time"
    | "checkbox"
    | "select"
    | "reference"
    | "lines";
  required: boolean;
  max_length?: number;
  min_length?: number;
  min_value?: number;
  max_value?: number;
  help_text?: string;
  choices?: { value: string; label: string; description?: string }[];
  endpoint?: string;
  columns?: { name: string; label: string; input: InputSchema }[];
  /** The model's own starting value for a new record (Odoo's `default_get`). */
  default?: string | number | boolean;
  /** The fields this one is judged with: an edit that sends it sends them too, as the form shows
   * them. */
  judged_with?: string[];
  /** A lines input whose rows have no saved order: no Move up and Move down. */
  reorderable?: boolean;
}
export interface ViewAction {
  key: string;
  model: string;
  route: string;
  view: string;
  parameters: Record<string, string>;
  endpoint: string;
}
export interface ViewMetadata {
  resource?: ModelConfig;
  hash: string;
  list: ViewNode;
  form: ViewNode;
  filters: ViewNode;
  actions: ViewAction[];
  create: { allowed: boolean; reason?: string; quiet?: boolean };
  view_mode?: string[];
  card?: {
    title: string;
    secondary: string;
    statuses: string;
    count: string;
    count_label: string;
    count_label_singular?: string;
    icon?: string;
    time?: string;
    time_label?: string;
    status_label?: string;
    tag?: string;
    tag_widget?: string;
    looks?: Record<string, Look>;
  };
  workspace?: {
    model: string;
    parent_filter: string;
    group_by: string;
    title: string;
    problem: string;
    rank: string;
    groups: string[];
    show_empty_groups: boolean;
    group_icons: Record<string, string>;
    item_icon: string;
    create_in_group: boolean;
    landing: string;
    scan_group: string;
    more_group: string;
    more_action: string;
    more_label: string;
    more_after: number;
    resource: ModelConfig;
  };
  /** Set on a model that another model's workspace opens, so its records open inside it. */
  workspace_parent?: {
    model: string;
    route: string;
    label: string;
    endpoint: string;
    title: string;
    parent_filter: string;
  };
}
export interface ListPage {
  count: number;
  next: string | null;
  previous: string | null;
  results: RecordData[];
}
export interface GroupPage {
  groups: {
    value: string | number;
    label: string;
    count: number;
    domain?: unknown[];
  }[];
  count: number;
  has_more: boolean;
  /** Set by the page itself (`live.ts`): an operation of the list can still change. */
  under_way?: boolean;
  /** Also set there: how many of its groups' rows were open at the last read. */
  opened?: number;
}
export interface ListContext {
  page: ListPage;
  search: string;
  start: number;
}
export interface ModelConfig {
  model: string;
  endpoint: string;
  route: string;
  label: string;
}
export interface RecordTrail {
  model: string;
  endpoint: string;
  route: string;
  label: string;
  listHref: string;
  pageHref: string;
  start: number;
  index: number;
  /** The list's own trail, which every record of it is reached from. */
  crumbs?: import("./navigation").Crumb[];
  /** Where a row names its own address (Attention lists several kinds). */
  routeField?: string;
  /** The field a row is named by, where it is not the shown page's. */
  titleField?: string;
  /** Rows that open inside their parent's workspace. */
  parent?: { route: string; field: string };
}

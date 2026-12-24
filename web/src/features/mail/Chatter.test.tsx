/** The chatter of a record: the timeline, the composer, files, mentions, edit and delete. The
 * server is a small stand-in for `/api/v1/mail/`, so every request the browser makes is seen. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ComponentType } from "react";
import { closeErrorDialog, currentErrorDialog } from "../../lib/error-dialog";
import { getNotifications } from "../../lib/notifications";
import { FormView } from "../../components/views/FormView";
import Plain from "./Chatter";
import "./register";

const Chatter = Plain as ComponentType<Record<string, unknown>>;
let client: QueryClient;
vi.mock("../../lib/services", () => ({
  useServices: () => ({ queryClient: client, startData: { csrf_token: "t" } }),
}));

vi.mock("@tanstack/react-router", () => ({
  useRouter: () => undefined,
  useLocation: () => ({ pathname: "/", hash: "", state: {} }),
  useNavigate: () => vi.fn(),
}));

const ann = { id: 1, username: "ann", name: "Ann Lee" };
const anna = { id: 2, username: "anna", name: "Anna Ray" };
let people = [ann, anna];
let serial = 0;
const entry = (over: Record<string, unknown> = {}) => ({
  id: ++serial,
  kind: "message",
  author: ann,
  body: "",
  created_at: new Date().toISOString(),
  edited_at: null,
  created: false,
  changes: [],
  attachments: [],
  can_edit: false,
  can_delete: false,
  ...over,
});
type Entry = ReturnType<typeof entry>;

/** Newest first, as the API gives them. */
let stored: Entry[];
let sent: { method: string; path: string; init: RequestInit }[];
let refuse: (() => Response) | null;
const PAGE = 3;
const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status });

async function server(input: URL | string, init: RequestInit = {}) {
  const url = new URL(String(input), window.location.origin);
  const method = init.method ?? "GET";
  if (method !== "GET") sent.push({ method, path: url.pathname, init });
  if (refuse && method !== "GET") return refuse();
  if (url.pathname.endsWith("/mentions/")) return json(people);
  if (method === "POST") {
    const made = entry({ body: "posted" });
    stored = [made, ...stored];
    return json(made, 201);
  }
  if (method === "DELETE") {
    stored = stored.filter((e) => !url.pathname.endsWith(`/${e.id}/`));
    return new Response(null, { status: 204 });
  }
  if (method === "PATCH") {
    const body = (JSON.parse(String(init.body)) as { body: string }).body;
    stored = stored.map((e) =>
      url.pathname.endsWith(`/${e.id}/`)
        ? { ...e, body, edited_at: new Date().toISOString() as never }
        : e,
    );
    return json(stored[0]);
  }
  const before = Number(url.searchParams.get("cursor") ?? Infinity);
  const left = stored.filter((e) => e.id < before);
  const results = left.slice(0, PAGE);
  return json({
    count: stored.length,
    next:
      left.length > PAGE
        ? `${url.origin}${url.pathname}?cursor=${results.at(-1)!.id}`
        : null,
    previous: null,
    results,
  });
}

let record = 0;
function open(entries: Entry[] = []) {
  stored = [...entries].sort((a, b) => b.id - a.id);
  client = new QueryClient();
  return render(
    <QueryClientProvider client={client}>
      <Chatter
        node={{ type: "chatter", key: "chatter", label: "" }}
        model="tenancy.Client"
        record={{ id: record }}
      />
    </QueryClientProvider>,
  );
}
const history = () => screen.findByRole("region", { name: "Record history" });
const items = async () => within(await history()).findAllByRole("article");
const textbox = () => screen.getByRole("textbox");
const file = (name: string, text = "x") => new File([text], name);
const formOf = (index = 0) => sent[index].init.body as FormData;
const keyOf = (index: number) =>
  (sent[index].init.headers as Record<string, string>)["Idempotency-Key"];

beforeEach(() => {
  record += 1; // a draft is kept per record
  sent = [];
  refuse = null;
  people = [ann, anna];
  vi.stubGlobal("fetch", vi.fn(server));
});
afterEach(() => {
  cleanup();
  closeErrorDialog();
  vi.unstubAllGlobals();
});

it("has no Activity heading", async () => {
  open([entry({ body: "hello" })]);
  await items();
  expect(screen.queryByText(/activity/i)).toBeNull();
});

it("draws text as text and links only http and https", async () => {
  const bad = `<img src=x onerror="alert(1)"> <script>alert(2)</script> javascript:alert(3)`;
  open([
    entry({
      body: `${bad} see https://example.com/a?b=1, and http://example.org.`,
      attachments: [
        { id: 5, name: "<b>x</b>.txt", size: 10, previewable: false },
      ],
    }),
    entry({
      kind: "tracking",
      changes: [{ label: "Name", old: "<i>a</i>", new: "https://evil.test" }],
    }),
  ]);
  const region = await history();
  await items();
  expect(region.textContent).toContain(bad);
  expect(region.querySelectorAll("script, img, b, i")).toHaveLength(0);
  const links = [...region.querySelectorAll("a")].filter(
    (a) => !a.pathname.startsWith("/api/"),
  );
  expect(links.map((a) => a.getAttribute("href"))).toEqual([
    "https://example.com/a?b=1",
    "http://example.org",
  ]);
  for (const link of links) expect(link.rel).toBe("noopener noreferrer");
});

it("offers Edit and Delete only where the server allows them", async () => {
  open([
    entry({ body: "mine", can_edit: true, can_delete: true }),
    entry({ body: "theirs" }),
    entry({ body: "as administrator", can_delete: true }),
  ]);
  const [administered, theirs, mine] = await items();
  const names = (item: HTMLElement) =>
    within(item)
      .queryAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent);
  expect(names(mine)).toEqual(["Edit message", "Delete message"]);
  expect(names(theirs)).toEqual([]);
  expect(names(administered)).toEqual(["Delete message"]);
});

it("groups by day, newest first, with who, when and the exact time", async () => {
  const day = 86_400_000;
  const old = new Date(Date.now() - 40 * day);
  open([
    entry({ body: "oldest", created_at: old.toISOString() }),
    entry({
      body: "older",
      created_at: new Date(Date.now() - day).toISOString(),
    }),
    entry({ body: "newest" }),
  ]);
  await items();
  expect(
    screen.getAllByRole("heading").map((heading) => heading.textContent),
  ).toEqual([
    "Today",
    "Yesterday",
    old.toLocaleDateString("en-GB", { dateStyle: "long" }),
  ]);
  const [newest] = await items();
  expect(newest.textContent).toContain("Ann Lee");
  const time = newest.querySelector("time")!;
  expect(time.textContent).toBe("Just now");
  expect(time.title).toMatch(/\d{4}/);
});

it("says a tracked change in words, and never draws an empty line", async () => {
  open([
    entry({ kind: "tracking", created: true }),
    entry({
      kind: "tracking",
      author: null,
      changes: [
        { label: "Owner", old: "", new: "a record you cannot see" },
        { label: "Name", old: "A", new: "B" },
        // a long text: the server keeps no values
        { label: "Note", old: "", new: "" },
      ],
    }),
    entry({ kind: "tracking" }),
  ]);
  const [hidden, changed, created] = await items();
  expect(
    within(changed)
      .getAllByRole("listitem")
      .map((line) => line.textContent),
  ).toEqual([
    "Owner: None → a record you cannot see",
    "Name: A → B",
    "Note: changed",
  ]);
  expect(changed.textContent).toContain("System");
  expect(created.textContent).toContain("Created");
  expect(hidden.textContent).toContain("A change you cannot see.");
});

it("marks a note and an edited entry", async () => {
  open([
    entry({ body: "a message", edited_at: new Date().toISOString() }),
    entry({ body: "a note", kind: "note" }),
  ]);
  const [note, message] = await items();
  expect(note.dataset.kind).toBe("note");
  expect(note.textContent).toContain("Note");
  expect(message.textContent).toContain("edited");
  expect(note.textContent).not.toContain("edited");
});

it("loads older entries without repeating or losing one when somebody posts in between", async () => {
  open(Array.from({ length: 5 }, (_, i) => entry({ body: `entry ${i}` })));
  expect(await items()).toHaveLength(3);
  stored = [entry({ body: "in between" }), ...stored];
  await userEvent.click(screen.getByRole("button", { name: "Load older" }));
  await waitFor(() => expect(screen.getByText("entry 0")).toBeTruthy());
  for (let i = 0; i < 5; i++)
    expect(screen.getAllByText(`entry ${i}`)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Load older" })).toBeNull();
});

it("says in one line that nobody posted", async () => {
  open();
  expect(await screen.findByText("Nobody has posted here yet.")).toBeTruthy();
});

it("previews images and downloads everything else, an SVG too", async () => {
  const at = { created_at: new Date().toISOString() };
  open([
    entry({
      attachments: [
        { id: 7, name: "shot.png", size: 2048, previewable: true, ...at },
        { id: 8, name: "logo.svg", size: 5, previewable: false, ...at },
      ],
    }),
  ]);
  const image = await screen.findByRole("img", { name: "shot.png" });
  expect(image.getAttribute("src")).toBe("/api/v1/mail/attachments/7/preview");
  expect(screen.getAllByRole("img")).toHaveLength(1);
  const link = screen.getByRole("link", { name: /logo\.svg/ });
  expect(link.getAttribute("href")).toBe("/api/v1/mail/attachments/8/download");
});

it("opens one box for a message and for a note, and says who can read it and who is told", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  const hint = "Everybody who can open this record can read it.";
  const followers = `${hint} Its followers and the people you mention are told.`;
  expect(screen.getByText(followers)).toBeTruthy();
  await userEvent.type(textbox(), "kept");
  await userEvent.click(screen.getByRole("button", { name: "Log note" }));
  const mentioned = `${hint} Only the people you mention are told.`;
  expect(screen.getByText(mentioned)).toBeTruthy();
  expect((textbox() as HTMLTextAreaElement).value).toBe("kept");
  await userEvent.click(screen.getByRole("button", { name: "Log" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].path).toBe(
    `/api/v1/mail/threads/tenancy.client/${record}/messages/`,
  );
  expect(JSON.parse(String(sent[0].init.body))).toEqual({
    kind: "note",
    body: "kept",
    mentions: [],
  });
  await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
  expect(getNotifications().polite.message).toBe("Note logged.");
  expect(await screen.findByText("posted")).toBeTruthy();
});

it("refuses an empty post and allows a file alone", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "   ");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(screen.getByRole("alert").textContent).toBe(
    "Write something or attach a file.",
  );
  expect(sent).toHaveLength(0);
  fireEvent.drop(textbox(), {
    dataTransfer: { files: [file("a.txt"), file("b.txt")], types: ["Files"] },
  });
  await userEvent.click(screen.getByRole("button", { name: "Remove a.txt" }));
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect((formOf().getAll("files") as File[]).map((f) => f.name)).toEqual([
    "b.txt",
  ]);
  expect(sent[0].init.headers).not.toHaveProperty("Content-Type");
});

it("never takes the focus back after a picked mention", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "@ann");
  await screen.findAllByRole("option");
  fireEvent.keyDown(textbox(), { key: "Enter" });
  const send = screen.getByRole("button", { name: "Send" });
  send.focus(); // the next key comes before the next frame
  await new Promise((done) =>
    requestAnimationFrame(() => requestAnimationFrame(done)),
  );
  expect(document.activeElement).toBe(send);
});
it("mentions by keyboard, only from the list; a typed name is plain text", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "@ann");
  expect(
    (await screen.findAllByRole("option")).map((o) => o.textContent),
  ).toEqual(["Ann Lee", "Anna Ray"]);
  await userEvent.keyboard("{ArrowDown}");
  const chosen = screen.getByRole("option", { selected: true });
  expect(textbox().getAttribute("aria-activedescendant")).toBe(chosen.id);
  await userEvent.keyboard("{Enter}");
  expect((textbox() as HTMLTextAreaElement).value).toBe("@Anna Ray ");
  expect(screen.queryByRole("option")).toBeNull();
  await userEvent.type(textbox(), "and @Ann Lee ");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(JSON.parse(String(sent[0].init.body))).toMatchObject({
    mentions: [2],
  });
});

it("shows the login name only where two people have one name", async () => {
  people = [ann, anna, { id: 3, username: "ann2", name: "Ann Lee" }];
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Log note" }),
  );
  await userEvent.type(textbox(), "@ann");
  expect(
    (await screen.findAllByRole("option")).map((o) => o.textContent),
  ).toEqual(["Ann Lee (ann)", "Anna Ray", "Ann Lee (ann2)"]);
});

it("tells only the namesake who is still in the text", async () => {
  people = [ann, { id: 3, username: "ann2", name: "Ann Lee" }];
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Log note" }),
  );
  await userEvent.type(textbox(), "@ann");
  await userEvent.click(
    await screen.findByRole("option", { name: "Ann Lee (ann)" }),
  );
  await userEvent.clear(textbox());
  await userEvent.type(textbox(), "@ann");
  await userEvent.click(
    await screen.findByRole("option", { name: "Ann Lee (ann2)" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Log" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(JSON.parse(String(sent[0].init.body))).toMatchObject({
    mentions: [3],
  });
});

it("says the limit of a text that is too long", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Log note" }),
  );
  await userEvent.type(textbox(), "long");
  const words = "A text may be at most 65,536 characters long.";
  refuse = () => json({ body: [words] }, 400);
  await userEvent.click(screen.getByRole("button", { name: "Log" }));
  await waitFor(() => expect(currentErrorDialog()?.message).toContain(words));
  expect((textbox() as HTMLTextAreaElement).value).toBe("long");
});

it("sends with Ctrl Enter, says so, and leaves Enter to the text and the picker", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  expect(screen.getByText("or press").textContent).toBe("or press CtrlEnter");
  await userEvent.type(textbox(), "one{Enter}two @ann");
  await screen.findAllByRole("option");
  await userEvent.keyboard("{Control>}{Enter}{/Control}");
  expect((textbox() as HTMLTextAreaElement).value).toBe("one\ntwo @Ann Lee ");
  expect(sent).toHaveLength(0);
  // an input method that is still composing a word keeps the key
  fireEvent.keyDown(textbox(), {
    key: "Enter",
    ctrlKey: true,
    isComposing: true,
  });
  expect(sent).toHaveLength(0);
  await userEvent.keyboard("{Control>}{Enter}{/Control}");
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(JSON.parse(String(sent[0].init.body))).toMatchObject({
    body: "one\ntwo @Ann Lee ",
    mentions: [1],
  });
});

it("saves an edit with Ctrl Enter and leaves the open message box alone", async () => {
  open([entry({ body: "first", can_edit: true })]);
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "not yet");
  await userEvent.click(screen.getByRole("button", { name: "Edit message" }));
  const edited = screen.getByRole("textbox", { name: "Text of the message" });
  await userEvent.type(edited, " words{Control>}{Enter}{/Control}");
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].method).toBe("PATCH");
  expect(await screen.findByText("first words")).toBeTruthy();
  expect((textbox() as HTMLTextAreaElement).value).toBe("not yet");
});

it("clears the history from the screen when the person may no longer read it", async () => {
  open([entry({ body: "for the team" })]);
  await items();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json({ detail: "Not found." }, 404)),
  );
  await client.invalidateQueries();
  expect(await screen.findByText("Could not load the history.")).toBeTruthy();
  expect(screen.queryByText("for the team")).toBeNull();
});

it("Escape closes the picker and nothing else", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "@");
  await screen.findAllByRole("option");
  const outer = vi.fn((event: Event) => event.defaultPrevented);
  window.addEventListener("keydown", outer);
  await userEvent.keyboard("{Escape}");
  window.removeEventListener("keydown", outer);
  expect(outer).toHaveReturnedWith(true);
  expect(screen.queryByRole("option")).toBeNull();
  expect((textbox() as HTMLTextAreaElement).value).toBe("@");
});

it("keeps the text and the files of a refused post and shows the server's sentence", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "big");
  fireEvent.drop(textbox(), {
    dataTransfer: { files: [file("big.zip")], types: ["Files"] },
  });
  const words = "The files of one message may be at most 25 MB together.";
  refuse = () => json({ detail: words }, 413);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(currentErrorDialog()?.message).toBe(words));
  expect((textbox() as HTMLTextAreaElement).value).toBe("big");
  expect(screen.getByText("big.zip")).toBeTruthy();
});

it("retries a lost post with its key, and gives changed files a new one", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  const drop = (name: string) =>
    fireEvent.drop(textbox(), {
      dataTransfer: { files: [file(name)], types: ["Files"] },
    });
  drop("a.txt");
  refuse = () => {
    throw new TypeError("Failed to fetch");
  };
  const send = () => screen.getByRole("button", { name: "Send" });
  await userEvent.click(send());
  await waitFor(() => expect(sent).toHaveLength(1));
  await waitFor(() => expect(send().dataset.loading).toBeUndefined());
  await userEvent.click(send());
  await waitFor(() => expect(sent).toHaveLength(2));
  await waitFor(() => expect(send().dataset.loading).toBeUndefined());
  await userEvent.click(screen.getByRole("button", { name: "Remove a.txt" }));
  drop("a.txt");
  await userEvent.click(send());
  await waitFor(() => expect(sent).toHaveLength(3));
  expect(keyOf(1)).toBe(keyOf(0));
  expect(keyOf(2)).not.toBe(keyOf(0));
});

it("keeps the key of a lost post when the box is closed and opened again", async () => {
  open();
  const button = await screen.findByRole("button", { name: "Send message" });
  await userEvent.click(button);
  await userEvent.type(textbox(), "once only");
  refuse = () => {
    throw new TypeError("Failed to fetch");
  };
  const send = () => screen.getByRole("button", { name: "Send" });
  await userEvent.click(send());
  await waitFor(() => expect(sent).toHaveLength(1));
  await waitFor(() => expect(send().dataset.loading).toBeUndefined());
  await userEvent.click(button);
  await userEvent.click(button);
  refuse = null;
  await userEvent.click(send());
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(keyOf(1)).toBe(keyOf(0));
});

it("posts once when Send is pressed twice", async () => {
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Send message" }),
  );
  await userEvent.type(textbox(), "once");
  await userEvent.dblClick(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("posted")).toBeTruthy();
  expect(sent).toHaveLength(1);
});

it("keeps an unsent post when the form is drawn again", async () => {
  const first = open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Log note" }),
  );
  await userEvent.type(textbox(), "half written");
  first.unmount();
  open();
  await history();
  expect((textbox() as HTMLTextAreaElement).value).toBe("half written");
  expect(screen.getByRole("button", { name: "Log" })).toBeTruthy();
});

it("closes the box with its own button and keeps what was written", async () => {
  open();
  const button = await screen.findByRole("button", { name: "Log note" });
  await userEvent.click(button);
  await userEvent.type(textbox(), "later");
  await userEvent.click(button);
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(button.getAttribute("aria-expanded")).toBe("false");
  await userEvent.click(button);
  expect((textbox() as HTMLTextAreaElement).value).toBe("later");
  await userEvent.click(screen.getByRole("button", { name: "Log" }));
  await waitFor(() => expect(document.activeElement).toBe(button));
});

it("edits in place and asks before it deletes", async () => {
  open([entry({ body: "first", can_edit: true, can_delete: true })]);
  await userEvent.click(
    await screen.findByRole("button", { name: "Edit message" }),
  );
  await userEvent.clear(textbox());
  await userEvent.type(textbox(), "second");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("second")).toBeTruthy();
  expect(sent[0].method).toBe("PATCH");
  await waitFor(() =>
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Edit message" }),
    ),
  );
  await userEvent.click(screen.getByRole("button", { name: "Delete message" }));
  const dialog = await screen.findByRole("dialog");
  expect(sent).toHaveLength(1);
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  expect(await screen.findByText("Nobody has posted here yet.")).toBeTruthy();
  expect(sent[1].method).toBe("DELETE");
  await waitFor(() =>
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Send message" }),
    ),
  );
});

/** On a busy PC the next frame can come while the dialog, or the box, is still open. */
const framesComeEarly = () =>
  vi.stubGlobal("requestAnimationFrame", (frame: FrameRequestCallback) => {
    queueMicrotask(() => frame(0));
    return 0;
  });
const focused = () => document.activeElement?.textContent;

it("gives the focus to Edit when a frame comes before the box has closed", async () => {
  framesComeEarly();
  open([entry({ body: "first", can_edit: true, can_delete: true })]);
  await userEvent.click(
    await screen.findByRole("button", { name: "Edit message" }),
  );
  await userEvent.type(textbox(), " and more");
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("first and more");
  await waitFor(() => expect(focused()).toBe("Edit message"));
});

it("gives the focus on when a frame comes before the dialog has closed", async () => {
  framesComeEarly();
  open([entry({ body: "first", can_delete: true })]);
  await userEvent.click(
    await screen.findByRole("button", { name: "Delete message" }),
  );
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await screen.findByText("Nobody has posted here yet.");
  await waitFor(() => expect(focused()).toBe("Send message"));
});

/** Save and Edit of the record draw the chatter again: another component, the same draft. */
const drawAgain = (first: ReturnType<typeof open>) => {
  first.unmount();
  return open(stored);
};

it("keeps a file that was chosen while the page was drawn again", async () => {
  const first = open();
  await userEvent.click(screen.getByRole("button", { name: "Log note" }));
  await userEvent.type(textbox(), "half written");
  const input = first.container.querySelector("input[type=file]")!;
  drawAgain(first);
  Object.defineProperty(input, "files", {
    value: [new File(["x"], "shot.png", { type: "image/png" })],
  });
  input.dispatchEvent(new Event("change", { bubbles: true }));
  expect(await screen.findByText("shot.png")).toBeTruthy();
  expect((textbox() as HTMLTextAreaElement).value).toBe("half written");
});

it("closes the box when the page was drawn again while the post was under way", async () => {
  const first = open();
  await userEvent.click(screen.getByRole("button", { name: "Send message" }));
  await userEvent.type(textbox(), "on its way");
  let answer = () => {};
  const plain = globalThis.fetch;
  vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
    if (init.method === "POST")
      await new Promise<void>((resolve) => (answer = resolve));
    return plain(input, init);
  });
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  drawAgain(first);
  expect((textbox() as HTMLTextAreaElement).value).toBe("on its way");
  answer();
  await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
});

it("gives the focus back to Delete when nothing was deleted", async () => {
  open([entry({ body: "stays", can_delete: true })]);
  const button = await screen.findByRole("button", { name: "Delete message" });
  await userEvent.click(button);
  const dialog = await screen.findByRole("dialog");
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(document.activeElement).toBe(button));
});

it("never shows one record's draft on another record with the same number", async () => {
  // The form draws both with one component; the key is what tells them apart.
  const form = {
    type: "form",
    key: "form",
    label: "Client",
    title: "name",
    children: [{ type: "chatter", key: "chatter", label: "" }],
  };
  stored = [];
  client = new QueryClient();
  const draw = (model: string) => (
    <QueryClientProvider client={client}>
      <FormView
        node={form}
        record={{ id: record, name: "One" }}
        declaredActions={[]}
        run={() => undefined}
        model={model}
      />
    </QueryClientProvider>
  );
  const shown = render(draw("tenancy.Client"));
  await userEvent.click(
    await screen.findByRole("button", { name: "Log note" }, { timeout: 5000 }),
  );
  await userEvent.type(textbox(), "for the client");
  shown.rerender(draw("tenancy.Project"));
  await history();
  expect(screen.queryByRole("textbox")).toBeNull();
});

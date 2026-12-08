import { fireEvent, render, screen, within } from "@testing-library/react";
import {
  Alert,
  Badge,
  Button,
  Card,
  AppShell,
  DataTable,
  Dialog,
  FilePick,
  ItemList,
  ListRow,
  LoadingStatus,
  Progress,
  RowMenu,
  TextField,
} from "../components/primitives";
import GlobalError from "../app/global-error";

test("application shell exposes navigation and skip target", () => {
  render(
    <AppShell current="Convert">
      <h1>Work</h1>
    </AppShell>,
  );
  expect(screen.getByRole("navigation", { name: "Primary" })).toBeVisible();
  const version = screen.getByLabelText(
    `Version ${process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}`,
  );
  expect(version.tagName).toBe("SUB");
  expect(version).toHaveTextContent(
    `v${process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}`,
  );
  expect(version.parentElement).toHaveTextContent("Markweave");
  expect(screen.getByRole("link", { name: "2docx" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(screen.queryByRole("link", { name: "Templates" })).toBeNull();
  expect(screen.queryByRole("link", { name: /2md/ })).toBeNull();
  expect(screen.getByText("2md")).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByText("Templates")).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  expect(screen.getByRole("main")).toHaveAttribute("id", "main");
});

const admin = {
  active: true,
  effective_idle_minutes: 15,
  id: "00000000-0000-4000-8000-000000000001",
  password_change_required: false,
  role: "admin" as const,
  username: "Admin",
};

test.each([
  ["Convert", "2docx"],
  ["Presentations", "2pptx"],
  ["Revert", "2md, Experimental"],
  ["Templates", "Templates"],
  ["Admin", "Administration"],
  ["Users", "Administration"],
  ["LLM settings", "Administration"],
  ["API tokens", "Account"],
  ["Composer", "Drafts"],
  ["Composer connections", "Connections"],
] as const)("%s identifies the current page and workspace", (current, name) => {
  render(
    <AppShell current={current} user={admin}>
      Work
    </AppShell>,
  );
  expect(screen.getByRole("link", { name }).getAttribute("aria-current")).toBe(
    ["Users", "LLM settings"].includes(current) ? null : "page",
  );
  const workspace = screen.getByRole("link", {
    name: current.startsWith("Composer") ? "Composer" : "Convert",
  });
  expect(workspace.getAttribute("aria-current")).toBe(
    ["Convert", "Composer"].includes(current) ? "page" : null,
  );
  expect(workspace.getAttribute("data-active")).toBe(
    ["Convert", "Presentations", "Revert", "Templates"].includes(current) ||
      current.startsWith("Composer")
      ? "true"
      : null,
  );
  expect(
    screen
      .getByRole("button", { name: "Admin" })
      .classList.contains("bg-subtle"),
  ).toBe(["Admin", "LLM settings", "Users", "API tokens"].includes(current));
  const groups = screen.getAllByRole("group");
  for (const group of groups) {
    expect(
      group.querySelectorAll('[aria-current="page"]').length,
    ).toBeLessThanOrEqual(1);
  }
  expect(screen.queryByRole("link", { name: "Connections" }) !== null).toBe(
    current.startsWith("Composer"),
  );
});

test("mobile and account menus expose actions and close with Escape", () => {
  const signOut = vi.fn();
  render(
    <AppShell current="Revert" nativeNavigation onLogout={signOut} user={admin}>
      Work
    </AppShell>,
  );
  const menu = screen.getByRole("button", { name: "Open menu, 2md" });
  expect(menu).toHaveTextContent("2md");
  fireEvent.click(menu);
  expect(menu).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("button", { name: "Close menu" })).toBe(menu);
  expect(
    screen.getByRole("link", { name: "2md, Experimental" }),
  ).toHaveAttribute("href", "/revert");
  fireEvent.keyDown(screen.getByRole("link", { name: "2md, Experimental" }), {
    key: "Escape",
  });
  expect(menu).toHaveAttribute("aria-expanded", "false");
  expect(menu).toHaveFocus();
  const account = screen.getByRole("button", { name: "Admin" });
  fireEvent.click(account);
  expect(account).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  expect(signOut).toHaveBeenCalledOnce();
  fireEvent.keyDown(screen.getByRole("link", { name: "Administration" }), {
    key: "Escape",
  });
  expect(account).toHaveAttribute("aria-expanded", "false");
  expect(account).toHaveFocus();
});

test("renewal and standard accounts retain navigation restrictions", () => {
  const { rerender } = render(
    <AppShell
      current="Password"
      user={{ ...admin, password_change_required: true }}
    >
      Work
    </AppShell>,
  );
  expect(screen.queryByRole("link", { name: "Composer" })).toBeNull();
  expect(screen.getByText("Composer")).toHaveAttribute("aria-disabled", "true");
  expect(screen.queryByRole("link", { name: "Administration" })).toBeNull();
  rerender(
    <AppShell current="Convert" user={{ ...admin, role: "user" }}>
      Work
    </AppShell>,
  );
  expect(screen.queryByRole("link", { name: "Administration" })).toBeNull();
  expect(screen.getByRole("link", { name: "Account" })).toHaveAttribute(
    "href",
    "/tokens",
  );
});

test.each([
  ["Composer", "Drafts"],
  ["Composer connections", "Connections"],
  ["Composer templates", "Templates"],
  ["Admin", "Admin"],
  ["Users", "Admin"],
  ["LLM settings", "Admin"],
  ["API tokens", "Account"],
] as const)("%s exposes its short mobile menu label", (current, label) => {
  render(
    <AppShell current={current} user={admin}>
      Work
    </AppShell>,
  );
  expect(
    screen.getByRole("button", { name: `Open menu, ${label}` }),
  ).toHaveTextContent(label);
});

test("form and status primitives retain accessible names", () => {
  render(
    <>
      <TextField label="Name" name="name" />
      <Alert tone="danger">Failed</Alert>
      <LoadingStatus loading>Ignored</LoadingStatus>
      <Progress label="Upload" value={42} />
    </>,
  );
  expect(screen.getByRole("textbox", { name: "Name" })).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("Failed");
  expect(screen.getByText("Loading…")).toHaveAttribute("aria-busy", "true");
  expect(screen.getByRole("progressbar", { name: "Upload" })).toHaveValue(42);
});

test("dialog, table, and list primitives expose structure", () => {
  const onClose = vi.fn();
  render(
    <>
      <Dialog onClose={onClose} open title="Confirm">
        Body
      </Dialog>
      <Dialog onClose={onClose} open title="Second">
        More
      </Dialog>
      <DataTable caption="Jobs">
        <tbody>
          <tr>
            <td>One</td>
          </tr>
        </tbody>
      </DataTable>
      <ItemList label="Templates">
        <li>Default</li>
      </ItemList>
    </>,
  );
  expect(screen.getByRole("dialog", { name: "Confirm" })).toBeVisible();
  const dialogs = screen.getAllByRole("dialog");
  expect(dialogs[0]!.getAttribute("aria-labelledby")).not.toBe(
    dialogs[1]!.getAttribute("aria-labelledby"),
  );
  expect(screen.getByRole("table", { name: "Jobs" })).toBeVisible();
  expect(screen.getByRole("list", { name: "Templates" })).toBeVisible();
});

test("dialog is modal, handles Escape, closes, and restores focus", () => {
  const onClose = vi.fn();
  const trigger = document.createElement("button");
  document.body.append(trigger);
  trigger.focus();
  const { rerender } = render(
    <Dialog onClose={onClose} open title="Confirm">
      Body
    </Dialog>,
  );
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveAttribute("open");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledOnce();
  fireEvent(dialog, new Event("cancel", { bubbles: false, cancelable: true }));
  expect(onClose).toHaveBeenCalledTimes(2);
  rerender(
    <Dialog onClose={onClose} open={false} title="Confirm">
      Body
    </Dialog>,
  );
  expect(dialog).not.toHaveAttribute("open");
  expect(trigger).toHaveFocus();
  trigger.remove();
});

test("row menus share an action column and return focus when dismissed", () => {
  const manage = vi.fn();
  render(
    <ItemList label="Templates">
      <ListRow
        title="Shared"
        actions={<Button>Download shared</Button>}
        reserveMenuSlot
      />
      <ListRow
        title="Owned"
        actions={<Button>Download owned</Button>}
        menu={
          <RowMenu label="More actions for Owned">
            <Button onClick={manage}>Manage</Button>
          </RowMenu>
        }
      />
    </ItemList>,
  );
  const [shared, owned] = screen.getAllByRole("listitem");
  expect(shared!.querySelector('[aria-hidden="true"]')).toHaveClass("w-8");
  const summary = screen.getByLabelText("More actions for Owned");
  const details = summary.closest("details")!;
  const action = screen.getByRole("button", { name: "Manage" });
  expect(action.parentElement).toHaveClass("shadow-(--shadow-overlay)");
  expect(summary.closest("[class*='grid-cols-']")).toHaveClass(
    "grid-cols-[minmax(5.5rem,max-content)_2rem]",
  );
  fireEvent.click(summary);
  expect(owned).toContainElement(summary);
  expect(details).toHaveAttribute("open");
  action.focus();
  fireEvent.keyDown(action, { key: "Escape" });
  expect(details).not.toHaveAttribute("open");
  expect(summary).toHaveFocus();
  fireEvent.click(summary);
  fireEvent.click(action);
  expect(manage).toHaveBeenCalledOnce();
  expect(details).not.toHaveAttribute("open");
  expect(summary).toHaveFocus();
});

test("informational and settled loading states render", () => {
  render(
    <>
      <Alert>Notice</Alert>
      <LoadingStatus loading={false}>Ready</LoadingStatus>
    </>,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("Notice");
  expect(screen.getByText("Ready")).toHaveAttribute("aria-busy", "false");
});

test("global error exposes a safe retry without reflecting error details", () => {
  const reset = vi.fn();
  const { container } = render(
    <GlobalError error={new Error("private detail")} reset={reset} />,
  );
  expect(
    screen.getByRole("heading", { name: "Something went wrong" }),
  ).toBeVisible();
  expect(container).not.toHaveTextContent("private detail");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(reset).toHaveBeenCalledOnce();
  expect(container.querySelector("[style]")).toBeNull();
});

test("shared controls retain variants, names and file selection", () => {
  const choose = vi.fn();
  render(
    <Card>
      <Button size="sm" variant="danger-outline">
        Remove
      </Button>
      <FilePick
        aria-label="Reference"
        choose="Choose file"
        onChange={choose}
        size="sm"
      />
      <ItemList label="References">
        <ListRow
          title="Reference"
          meta="Shared"
          tag={<Badge tone="warning">Archived</Badge>}
          actions={<Button>Download</Button>}
        />
      </ItemList>
      <ListRow title="No optional content" />
    </Card>,
  );
  expect(screen.getByRole("button", { name: "Remove" })).toHaveAttribute(
    "data-variant",
    "danger-outline",
  );
  const input = screen.getByLabelText("Reference");
  expect(input).toHaveAccessibleName("Reference");
  fireEvent.change(input, {
    target: { files: [new File(["x"], "source.md")] },
  });
  expect(choose).toHaveBeenCalledOnce();
  const fileLabel = screen.getByText("Choose file");
  expect(fileLabel).toHaveAttribute("for", input.id);
  expect(fileLabel).toHaveAttribute("data-size", "sm");
  expect(screen.getByText("Archived")).toHaveAttribute("data-tone", "warning");
});

test("dialog footer submits its form outside the scrollport", () => {
  const submitted = vi.fn();
  render(
    <Dialog
      footer={
        <Button form="edit" type="submit">
          Save changes
        </Button>
      }
      onClose={vi.fn()}
      open
      size="form"
      title="Edit"
    >
      <form
        id="edit"
        onSubmit={(event) => {
          event.preventDefault();
          submitted();
        }}
      >
        <TextField label="Name" name="name" />
      </form>
    </Dialog>,
  );
  const dialog = screen.getByRole("dialog", { name: "Edit" });
  const button = within(dialog).getByRole<HTMLButtonElement>("button", {
    name: "Save changes",
  });
  expect(dialog).toHaveAttribute("data-size", "form");
  const close = within(dialog).getByRole("button", { name: "Close" });
  expect(close).toHaveClass("size-11", "px-0");
  expect(close.querySelector("svg")).toHaveClass("size-4", "shrink-0");
  expect(button.closest("footer")?.parentElement).toBe(dialog);
  expect(button.form?.parentElement).toHaveClass("dialog-body");
  fireEvent.click(button);
  expect(submitted).toHaveBeenCalledOnce();
});

test("only list rows that need a menu keep space after the trailing action", () => {
  render(
    <ItemList label="Records">
      <ListRow title="Token" actions={<Button>Revoke</Button>} />
      <ListRow
        title="Template"
        actions={<Button>Download</Button>}
        reserveMenuSlot
      />
    </ItemList>,
  );
  expect(
    screen.getByRole("button", { name: "Revoke" }).parentElement
      ?.nextElementSibling,
  ).toBeNull();
  expect(
    screen.getByRole("button", { name: "Revoke" }).closest("li"),
  ).toHaveClass("grid-cols-[minmax(0,1fr)_auto]");
  expect(
    screen.getByRole("button", { name: "Download" }).parentElement
      ?.nextElementSibling,
  ).toHaveAttribute("aria-hidden", "true");
});

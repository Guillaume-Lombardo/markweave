"use client";

import Link from "next/link";
import {
  forwardRef,
  type ComponentPropsWithoutRef,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import type { EffectiveUser } from "../src/auth/controller";

type Tone = "info" | "danger" | "success" | "warning";
type ButtonVariant =
  "primary" | "secondary" | "ghost" | "danger" | "danger-outline";

export function Button({
  variant = "secondary",
  size = "md",
  className = "",
  type = "button",
  ...props
}: ComponentPropsWithoutRef<"button"> & {
  variant?: ButtonVariant;
  size?: "md" | "sm";
}) {
  return (
    <button
      {...props}
      className={`ui-button ${className}`}
      data-size={size}
      data-variant={variant}
      type={type}
    />
  );
}

function MarkweaveIcon({
  size,
  loading,
}: {
  size: "small" | "large";
  loading: "eager" | "lazy";
}) {
  return (
    // A native image keeps the static SVG free of Next Image's inline style.
    // eslint-disable-next-line @next/next/no-img-element
    <img
      alt=""
      decoding="async"
      height={size === "small" ? 26 : 44}
      loading={loading}
      src="/markweave-icon.svg"
      width={size === "small" ? 24 : 40}
    />
  );
}

export function Wordmark({ version = false }: { version?: boolean }) {
  return (
    <span className="flex shrink-0 items-center gap-2">
      <MarkweaveIcon loading="eager" size="small" />
      <span className="text-[15px] font-semibold whitespace-nowrap">
        Markweave
        {version && (
          <sub
            aria-label={`Version ${process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}`}
            className="ml-1 font-mono text-[11px] font-normal text-muted"
          >
            v{process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}
          </sub>
        )}
      </span>
    </span>
  );
}

const conversionLinks = [
  ["Convert", "/convert", "2docx"],
  ["Presentations", "/presentations", "2pptx"],
  ["Revert", "/revert", "2md"],
  ["Templates", "/templates", "Templates"],
] as const;

const composerLinks = [
  ["Composer", "/composer", "Drafts"],
  ["Composer library", "/composer/library", "Library"],
  ["Composer authors", "/composer/authors", "Authors"],
  ["Composer templates", "/composer/fill-templates", "Typed templates"],
  ["Composer connections", "/composer/connections", "My connections"],
] as const;

export function AppShell({
  children,
  current,
  nativeNavigation = false,
  onLogout,
  pending = false,
  user,
}: {
  children: ReactNode;
  current:
    | (typeof conversionLinks)[number][0]
    | (typeof composerLinks)[number][0]
    | "Password"
    | "Admin"
    | "Users"
    | "API tokens";
  nativeNavigation?: boolean;
  onLogout?: () => void;
  pending?: boolean;
  user?: EffectiveUser;
}) {
  const NavigationLink = nativeNavigation ? "a" : Link;
  const [mobileOpen, setMobileOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const mobileTrigger = useRef<HTMLButtonElement>(null);
  const accountTrigger = useRef<HTMLButtonElement>(null);
  const mobileId = useId();
  const accountId = useId();
  const composer = composerLinks.some(([key]) => current === key);
  const unlocked = user && !user.password_change_required;
  const closePanels = () => {
    setMobileOpen(false);
    setAccountOpen(false);
  };

  return (
    <>
      <a className="sr-only focus:not-sr-only" href="#main">
        Skip to content
      </a>
      <header className="relative z-30 border-b border-line bg-surface">
        <nav
          aria-label="Primary"
          className="relative mx-auto flex min-h-14 max-w-7xl flex-wrap items-center gap-x-2 px-3 text-sm/5 sm:px-4 lg:gap-x-5 lg:px-8"
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            if (mobileOpen) mobileTrigger.current?.focus();
            else if (accountOpen) accountTrigger.current?.focus();
            closePanels();
          }}
        >
          <Wordmark version />
          <div
            aria-label="Workspace"
            className="segmented [&>*]:px-1.5 lg:[&>*]:px-2"
            role="group"
          >
            <NavigationLink
              aria-current={!composer && unlocked ? "page" : undefined}
              href="/convert"
            >
              Convert
            </NavigationLink>
            {unlocked ? (
              <a aria-current={composer ? "page" : undefined} href="/composer">
                Composer
              </a>
            ) : (
              <span aria-disabled="true">Composer</span>
            )}
          </div>
          <button
            aria-controls={mobileId}
            aria-expanded={mobileOpen}
            aria-label="Menu"
            className="ui-button ml-auto size-11 px-0 lg:hidden"
            data-variant="ghost"
            onClick={() => setMobileOpen((value) => !value)}
            ref={mobileTrigger}
            type="button"
          >
            <svg
              aria-hidden="true"
              width="20"
              height="20"
              viewBox="0 0 20 20"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
            >
              <path d="M3 5h14M3 10h14M3 15h14" />
            </svg>
          </button>
          <div
            className={`${mobileOpen ? "nav-panel absolute inset-x-0 top-full grid gap-2 border-b border-line bg-surface p-4" : "hidden"} lg:static lg:flex lg:min-w-0 lg:flex-1 lg:animate-none lg:items-center lg:gap-3 lg:border-0 lg:p-0 lg:shadow-none`}
            id={mobileId}
          >
            <div
              aria-label={composer ? "Composer pages" : "Conversion pages"}
              className="flex flex-col lg:flex-row"
              role="group"
            >
              {(composer ? composerLinks : conversionLinks).map(
                ([key, href, label]) => {
                  const experimental = key === "Revert";
                  const content = (
                    <>
                      {label}
                      {experimental && (
                        <span className="experimental-stamp">Experimental</span>
                      )}
                    </>
                  );
                  return unlocked || key === "Convert" ? (
                    <NavigationLink
                      aria-current={current === key ? "page" : undefined}
                      aria-label={
                        experimental ? "2md, Experimental" : undefined
                      }
                      className={`nav-tab whitespace-nowrap ${key === "Templates" ? "lg:ml-2 lg:border-l lg:border-l-line lg:pl-3" : ""}`}
                      href={href}
                      key={key}
                      onClick={closePanels}
                    >
                      {content}
                    </NavigationLink>
                  ) : (
                    <span aria-disabled="true" className="nav-tab" key={key}>
                      {content}
                    </span>
                  );
                },
              )}
            </div>
            {user && (
              <div className="relative border-t border-line pt-2 lg:ml-auto lg:border-0 lg:pt-0">
                <button
                  aria-controls={accountId}
                  aria-expanded={accountOpen}
                  className="ui-button hidden max-w-36 lg:inline-flex"
                  data-size="sm"
                  data-variant="ghost"
                  onClick={() => setAccountOpen((value) => !value)}
                  ref={accountTrigger}
                  type="button"
                >
                  <span className="truncate">{user.username}</span>
                  <span aria-hidden="true">⌄</span>
                </button>
                <div
                  aria-label="Account options"
                  className={`grid gap-1 lg:absolute lg:top-full lg:right-0 lg:min-w-44 lg:rounded-card lg:border lg:border-line lg:bg-surface lg:p-2 ${accountOpen ? "lg:grid lg:shadow-(--shadow-overlay)" : "lg:hidden"}`}
                  id={accountId}
                  role="group"
                >
                  {unlocked && (
                    <NavigationLink
                      aria-current={
                        current === "API tokens" ? "page" : undefined
                      }
                      className="nav-tab"
                      href="/tokens"
                      onClick={closePanels}
                    >
                      Account / API tokens
                    </NavigationLink>
                  )}
                  {unlocked && user.role === "admin" && (
                    <NavigationLink
                      aria-current={
                        current === "Admin" || current === "Users"
                          ? "page"
                          : undefined
                      }
                      className="nav-tab"
                      href="/admin"
                      onClick={closePanels}
                    >
                      Administration
                    </NavigationLink>
                  )}
                  <Button
                    className="justify-start"
                    disabled={pending}
                    onClick={onLogout}
                    size="sm"
                    variant="ghost"
                  >
                    Sign out
                  </Button>
                </div>
              </div>
            )}
          </div>
        </nav>
      </header>
      <main
        className="mx-auto max-w-5xl space-y-6 px-4 py-6 lg:px-8 lg:py-8"
        id="main"
      >
        {children}
      </main>
    </>
  );
}

export function Card({
  className = "",
  ...props
}: ComponentPropsWithoutRef<"div">) {
  return <div {...props} className={`ui-card ${className}`} />;
}

export function Badge({
  children,
  tone = "info",
}: {
  children: ReactNode;
  tone?: Tone;
}) {
  return (
    <span className="ui-badge" data-tone={tone}>
      {children}
    </span>
  );
}

export function ListRow({
  title,
  meta,
  tag,
  actions,
}: {
  title: ReactNode;
  meta?: ReactNode;
  tag?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <li className="flex min-h-16 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 sm:flex-nowrap">
      <div className="min-w-0 flex-1">
        <div className="font-medium wrap-anywhere">{title}</div>
        {meta && (
          <div className="text-[13px]/[18px] wrap-anywhere text-muted">
            {meta}
          </div>
        )}
      </div>
      {tag}
      {actions && (
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {actions}
        </div>
      )}
    </li>
  );
}

export const FilePick = forwardRef<
  HTMLInputElement,
  ComponentPropsWithoutRef<"input"> & { choose: string }
>(function FilePick({ choose, className, ...props }, ref) {
  const id = useId();
  return (
    <span className={className}>
      <input
        {...props}
        className="peer sr-only"
        id={id}
        ref={ref}
        type="file"
      />
      <label
        className="ui-button cursor-pointer peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent"
        data-variant="secondary"
        htmlFor={id}
      >
        {choose}
      </label>
    </span>
  );
});

export function StatePage({
  title,
  children,
  embedded = false,
}: {
  title: string;
  children?: ReactNode;
  embedded?: boolean;
}) {
  const Container = embedded ? "section" : "main";
  return (
    <Container className="state-page">
      <MarkweaveIcon loading="lazy" size="large" />
      <h1>{title}</h1>
      {children}
    </Container>
  );
}

export const TextField = forwardRef<
  HTMLInputElement,
  { label: string } & ComponentPropsWithoutRef<"input">
>(function TextField({ label, ...props }, ref) {
  const id = props.id ?? props.name;
  return (
    <label className="grid gap-1.5 text-sm/5 font-medium" htmlFor={id}>
      {label}
      <input {...props} className={props.className} id={id} ref={ref} />
    </label>
  );
});

export function Alert({
  children,
  tone = "info",
}: {
  children: ReactNode;
  tone?: Tone;
}) {
  return (
    <div className="ui-alert" data-tone={tone} role="alert">
      {children}
    </div>
  );
}

export function LoadingStatus({
  children,
  loading,
}: {
  children: ReactNode;
  loading: boolean;
}) {
  return (
    <div aria-live="polite" aria-busy={loading}>
      {loading ? "Loading…" : children}
    </div>
  );
}

export function Progress({ label, value }: { label: string; value?: number }) {
  return (
    <label className="grid gap-2">
      {label}
      <progress
        className="ui-progress"
        data-indeterminate={value === undefined ? "" : undefined}
        max={100}
        value={value}
      >
        {value === undefined ? label : `${value}%`}
      </progress>
    </label>
  );
}

export function Dialog({
  children,
  onClose,
  open,
  title,
  wide = false,
}: {
  children: ReactNode;
  onClose: () => void;
  open: boolean;
  title: string;
  wide?: boolean;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const restoreFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      restoreFocus.current = document.activeElement as HTMLElement | null;
      dialog.showModal();
      dialog.querySelector<HTMLElement>("[data-initial-focus]")?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
      restoreFocus.current?.focus();
      restoreFocus.current = null;
    }
  }, [open]);

  useEffect(
    () => () => {
      restoreFocus.current?.focus();
    },
    [],
  );

  return (
    <dialog
      aria-labelledby={titleId}
      className={`ui-dialog ${wide ? "max-w-[35rem]" : ""}`}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      ref={dialogRef}
    >
      <h2 id={titleId}>{title}</h2>
      <div className="mt-4">{children}</div>
    </dialog>
  );
}

export function DataTable({
  caption,
  children,
}: {
  caption: string;
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse">
        <caption className="sr-only">{caption}</caption>
        {children}
      </table>
    </div>
  );
}

export function ItemList({
  children,
  label,
}: {
  children: ReactNode;
  label: string;
}) {
  return (
    <ul aria-label={label} className="ui-card divide-y divide-line" role="list">
      {children}
    </ul>
  );
}

export function AccessDenied() {
  return (
    <StatePage embedded title="Access denied">
      <p className="text-muted">Administrator access is required.</p>
      <Link className="ui-button" data-variant="primary" href="/convert">
        Back to Convert
      </Link>
    </StatePage>
  );
}

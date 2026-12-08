"use client";

import { withBasePath } from "../src/base-path";
import Link from "next/link";
import {
  Children,
  forwardRef,
  type ComponentPropsWithoutRef,
  type ComponentPropsWithRef,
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
}: ComponentPropsWithRef<"button"> & {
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
      src={withBasePath("/markweave-icon.svg")}
      width={size === "small" ? 24 : 40}
    />
  );
}

export function Wordmark({ version = false }: { version?: boolean }) {
  return (
    <span className="flex shrink-0 items-center gap-1 sm:gap-2">
      <MarkweaveIcon loading="eager" size="small" />
      <span className="text-[15px] font-semibold whitespace-nowrap">
        Markweave
        {version && (
          <sub
            aria-label={`Version ${process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}`}
            className="ml-0.5 font-mono text-[11px] font-normal text-muted max-[359px]:static max-[359px]:block max-[359px]:leading-3 sm:ml-1"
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
  ["Composer connections", "/composer/connections", "Connections"],
] as const;

// A document navigation leaves the Next.js router, so it needs the public
// base path that Next.js would otherwise add itself.
function NativeLink({
  href,
  ...props
}: Omit<ComponentPropsWithoutRef<"a">, "href"> & { href: `/${string}` }) {
  return <a {...props} href={withBasePath(href)} />;
}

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
    | "LLM settings"
    | "Users"
    | "API tokens";
  nativeNavigation?: boolean;
  onLogout?: () => void;
  pending?: boolean;
  user?: EffectiveUser;
}) {
  const NavigationLink = nativeNavigation ? NativeLink : Link;
  const [mobileOpen, setMobileOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const mobileTrigger = useRef<HTMLButtonElement>(null);
  const accountTrigger = useRef<HTMLButtonElement>(null);
  const mobileId = useId();
  const accountId = useId();
  const composer = composerLinks.some(([key]) => current === key);
  const unlocked = user && !user.password_change_required;
  const accountActive = [
    "Admin",
    "LLM settings",
    "Users",
    "API tokens",
  ].includes(current);
  const mobileLabels: Partial<Record<typeof current, string>> = {
    "Composer templates": "Templates",
    "Composer connections": "Connections",
    Admin: "Admin",
    "LLM settings": "Admin",
    Users: "Admin",
    "API tokens": "Account",
  };
  const workflow =
    mobileLabels[current] ??
    (composer ? composerLinks : conversionLinks).find(
      ([key]) => key === current,
    )?.[2] ??
    "2docx";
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
        {mobileOpen && (
          <div
            aria-hidden="true"
            className="fixed inset-x-0 top-14 bottom-0 z-20 bg-ink/25 lg:hidden dark:bg-black/50"
            data-mobile-menu-backdrop
            onClick={() => {
              closePanels();
              mobileTrigger.current?.focus();
            }}
            onMouseDown={(event) => event.preventDefault()}
          />
        )}
        <nav
          aria-label="Primary"
          className="relative z-30 mx-auto flex min-h-14 max-w-5xl flex-wrap items-center gap-x-1.5 gap-y-1 bg-surface px-4 py-1.5 text-sm/5 min-[360px]:max-[385px]:px-2 min-[360px]:max-[374px]:gap-x-1 lg:gap-x-5 lg:px-8 lg:py-0"
          onBlur={(event) => {
            if (
              mobileOpen &&
              !event.currentTarget.contains(event.relatedTarget)
            )
              setMobileOpen(false);
          }}
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            if (mobileOpen) mobileTrigger.current?.focus();
            else if (accountOpen) accountTrigger.current?.focus();
            closePanels();
          }}
        >
          <Wordmark version />
          <div className="flex min-w-0 flex-1 items-center gap-x-1.5 max-[359px]:min-w-max lg:contents">
            <div
              aria-label="Workspace"
              className="segmented shrink-0 max-sm:text-[13px] max-[359px]:[&>*]:px-2 min-[360px]:[&>*]:px-1 min-[390px]:[&>*]:px-1.5 lg:[&>*]:px-2"
              role="group"
            >
              <NavigationLink
                aria-current={current === "Convert" ? "page" : undefined}
                data-active={
                  conversionLinks.some(([key]) => key === current) || undefined
                }
                href="/convert"
              >
                Convert
              </NavigationLink>
              {unlocked ? (
                <NativeLink
                  aria-current={current === "Composer" ? "page" : undefined}
                  data-active={composer || undefined}
                  href="/composer"
                >
                  Composer
                </NativeLink>
              ) : (
                <span aria-disabled="true">Composer</span>
              )}
            </div>
            <Button
              aria-controls={mobileId}
              aria-expanded={mobileOpen}
              aria-label={mobileOpen ? "Close menu" : `Open menu, ${workflow}`}
              className="ml-auto min-h-11 w-14 min-w-11 flex-col gap-0 border-0 px-0 lg:hidden"
              onClick={() => setMobileOpen((value) => !value)}
              ref={mobileTrigger}
              variant="ghost"
            >
              {mobileOpen ? (
                <CloseIcon />
              ) : (
                <svg
                  aria-hidden="true"
                  width="16"
                  height="16"
                  viewBox="0 0 20 20"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                >
                  <path d="M3 5h14M3 10h14M3 15h14" />
                </svg>
              )}
              <span
                className={`max-w-full truncate text-[10px]/[12px] font-medium ${!mobileOpen && current === "Composer connections" ? "tracking-[-0.06em]" : "tracking-tight"}`}
              >
                {mobileOpen ? "Close" : workflow}
              </span>
            </Button>
          </div>
          <div
            className={`${mobileOpen ? "nav-panel absolute inset-x-0 top-full grid max-h-[calc(100dvh-3.5rem)] gap-2 overflow-y-auto border-b border-line bg-surface p-4 shadow-(--shadow-overlay)" : "hidden"} lg:static lg:flex lg:min-w-0 lg:flex-1 lg:animate-none lg:items-center lg:gap-3 lg:self-stretch lg:overflow-visible lg:border-0 lg:p-0 lg:shadow-none`}
            id={mobileId}
          >
            <div
              aria-label={composer ? "Composer pages" : "Conversion pages"}
              className="flex flex-col lg:flex-row lg:self-stretch"
              role="group"
            >
              {(composer ? composerLinks : conversionLinks).map(
                ([key, href, label]) => {
                  const experimental = key === "Revert";
                  const SectionLink = experimental
                    ? NativeLink
                    : NavigationLink;
                  const content = (
                    <>
                      {label}
                      {experimental && (
                        <span className="experimental-stamp">Experimental</span>
                      )}
                    </>
                  );
                  return unlocked || key === "Convert" ? (
                    <SectionLink
                      aria-current={current === key ? "page" : undefined}
                      aria-label={
                        experimental ? "2md, Experimental" : undefined
                      }
                      className={`menu-item nav-tab whitespace-nowrap ${key === "Templates" ? "lg:ml-2 lg:border-l lg:border-l-line lg:pl-3" : ""}`}
                      href={href}
                      key={key}
                      onClick={closePanels}
                    >
                      {content}
                    </SectionLink>
                  ) : (
                    <span
                      aria-disabled="true"
                      className="menu-item nav-tab"
                      key={key}
                    >
                      {content}
                    </span>
                  );
                },
              )}
            </div>
            {user && (
              <div className="relative border-t border-line pt-2 lg:ml-auto lg:border-0 lg:pt-0">
                <Button
                  aria-controls={accountId}
                  aria-expanded={accountOpen}
                  className={`hidden max-w-36 lg:inline-flex ${accountActive ? "bg-subtle text-ink" : ""}`}
                  onClick={() => setAccountOpen((value) => !value)}
                  ref={accountTrigger}
                  size="sm"
                  variant="ghost"
                >
                  <span className="truncate">{user.username}</span>
                  <Chevron />
                </Button>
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
                      className="menu-item"
                      href="/tokens"
                      onClick={closePanels}
                    >
                      Account
                    </NavigationLink>
                  )}
                  {unlocked && user.role === "admin" && (
                    <NavigationLink
                      aria-current={current === "Admin" ? "page" : undefined}
                      className="menu-item"
                      href="/admin"
                      onClick={closePanels}
                    >
                      Administration
                    </NavigationLink>
                  )}
                  <div className="mt-1 border-t border-line pt-1">
                    <Button
                      className="menu-item"
                      disabled={pending}
                      onClick={onLogout}
                      variant="ghost"
                    >
                      Sign out
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </nav>
      </header>
      <main
        className={`mx-auto max-w-5xl space-y-6 px-4 py-6 lg:px-8 lg:py-8 ${composer || current === "Revert" ? "frozen-workspace" : ""}`}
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
  className = "",
  tone = "info",
}: {
  children: ReactNode;
  className?: string;
  tone?: Tone;
}) {
  return (
    <span className={`ui-badge ${className}`} data-tone={tone}>
      {children}
    </span>
  );
}

export function Chevron({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      width="16"
      height="16"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
    >
      <path d="m4 6 4 4 4-4" />
    </svg>
  );
}

function CloseIcon() {
  return (
    <svg
      aria-hidden="true"
      className="size-4 shrink-0"
      width="16"
      height="16"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
    >
      <path d="m4 4 8 8m0-8-8 8" />
    </svg>
  );
}

export function RowMenu({
  label,
  children,
}: {
  label: string;
  children?: ReactNode;
}) {
  if (!children) return <span aria-hidden="true" className="w-8" />;
  return (
    <details
      className="relative"
      data-row-menu
      onKeyDown={(event) => {
        if (event.key === "Escape" && event.currentTarget.open) {
          event.stopPropagation();
          event.currentTarget.querySelector("summary")?.focus();
          event.currentTarget.open = false;
        }
      }}
    >
      <summary
        aria-label={label}
        className="ui-button w-8 list-none px-0"
        data-variant="ghost"
        data-size="sm"
      >
        ⋯
      </summary>
      <div
        className="nav-panel absolute top-full right-0 z-10 grid w-max max-w-[calc(100vw-4rem)] gap-1 rounded-card border border-line bg-surface p-2 shadow-(--shadow-overlay)"
        onClick={(event) => {
          if (
            !(event.target instanceof Element) ||
            !event.target.closest("button")
          )
            return;
          const details = event.currentTarget.closest("details");
          if (details?.open) {
            details.querySelector("summary")?.focus();
            details.open = false;
          }
        }}
      >
        {children}
      </div>
    </details>
  );
}

export function ListRow({
  title,
  meta,
  tag,
  actions,
  menu,
  reserveMenuSlot = false,
  compact = false,
}: {
  title: ReactNode;
  meta?: ReactNode;
  tag?: ReactNode;
  actions?: ReactNode;
  menu?: ReactNode;
  reserveMenuSlot?: boolean;
  compact?: boolean;
}) {
  const singleAction =
    !menu && !reserveMenuSlot && Children.toArray(actions).length === 1;
  return (
    <li
      className={`grid px-4 py-3 ${compact ? "gap-2" : "min-h-16 gap-3"} ${compact || singleAction ? "grid-cols-[minmax(0,1fr)_auto] items-center" : "grid-cols-1 items-start sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center"}`}
    >
      <div className="min-w-0">
        <div className="font-medium wrap-anywhere">{title}</div>
        {meta && (
          <div className="text-[13px]/[18px] wrap-break-word text-muted">
            {meta}
          </div>
        )}
      </div>
      <div className="flex max-w-full flex-wrap items-center justify-between gap-2 sm:justify-end">
        {tag && <div className="flex flex-wrap items-center gap-2">{tag}</div>}
        <div
          className={`ml-auto grid max-w-full items-center gap-2 ${menu || reserveMenuSlot ? "grid-cols-[minmax(5.5rem,max-content)_2rem]" : ""}`}
        >
          <div className="min-w-0 justify-self-end">{actions}</div>
          {menu ??
            (reserveMenuSlot && <span aria-hidden="true" className="w-8" />)}
        </div>
      </div>
    </li>
  );
}

export const FilePick = forwardRef<
  HTMLInputElement,
  Omit<ComponentPropsWithoutRef<"input">, "size"> & {
    choose: string;
    showFilename?: boolean;
    size?: "md" | "sm";
  }
>(function FilePick(
  {
    choose,
    className,
    id: providedId,
    onChange,
    showFilename = false,
    size = "md",
    ...props
  },
  ref,
) {
  const generatedId = useId();
  const id = providedId ?? generatedId;
  const [filename, setFilename] = useState("");
  const picker = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!showFilename) return;
    const form = picker.current?.closest("form");
    const clear = () => setFilename("");
    form?.addEventListener("reset", clear);
    return () => form?.removeEventListener("reset", clear);
  }, [showFilename]);
  return (
    <span className={className} ref={picker}>
      <input
        {...props}
        className="peer sr-only"
        id={id}
        onChange={(event) => {
          if (showFilename)
            setFilename(event.currentTarget.files?.[0]?.name ?? "");
          onChange?.(event);
        }}
        ref={ref}
        type="file"
      />
      <label
        className="ui-button cursor-pointer peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent"
        data-size={size}
        data-variant="secondary"
        htmlFor={id}
      >
        {choose}
      </label>
      {showFilename && filename && (
        <span className="ml-2 font-mono text-[13px]/[18px] wrap-anywhere">
          {filename}
        </span>
      )}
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
  { label: string; hideLabel?: boolean } & ComponentPropsWithoutRef<"input">
>(function TextField({ hideLabel, label, ...props }, ref) {
  const id = props.id ?? props.name;
  return (
    <label className="grid gap-1.5 text-sm/5 font-medium" htmlFor={id}>
      <span className={hideLabel ? "sr-only" : undefined}>{label}</span>
      <input {...props} className={props.className} id={id} ref={ref} />
    </label>
  );
});

export function Alert({
  children,
  role = "alert",
  tone = "info",
}: {
  children: ReactNode;
  role?: "alert" | "status";
  tone?: Tone;
}) {
  return (
    <div className="ui-alert" data-tone={tone} role={role}>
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
    <label className="ui-progress-track block">
      <span className="sr-only">{label}</span>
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
  closeDisabled = false,
  compact = false,
  footer,
  onClose,
  open,
  size = "confirmation",
  title,
  wide = false,
}: {
  children: ReactNode;
  closeDisabled?: boolean;
  compact?: boolean;
  footer?: ReactNode;
  onClose: () => void;
  open: boolean;
  size?: "confirmation" | "form";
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
      className="ui-dialog"
      data-compact={compact ? "" : undefined}
      data-size={size}
      data-side-sheet={wide ? "" : undefined}
      onCancel={(event) => {
        event.preventDefault();
        if (!closeDisabled) onClose();
      }}
      ref={dialogRef}
    >
      <header className="flex items-center justify-between gap-3 px-4 pt-4 sm:px-6 sm:pt-6">
        <h2 className="min-w-0 wrap-anywhere" id={titleId}>
          {title}
        </h2>
        <Button
          aria-label="Close"
          className="size-11 shrink-0 px-0 sm:size-8"
          disabled={closeDisabled}
          onClick={onClose}
          size="sm"
          variant="ghost"
        >
          <CloseIcon />
        </Button>
      </header>
      <div className="dialog-body">{children}</div>
      {footer && <footer className="dialog-actions">{footer}</footer>}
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
  className = "",
  label,
}: {
  children: ReactNode;
  className?: string;
  label: string;
}) {
  return (
    <ul
      aria-label={label}
      className={`ui-card divide-y divide-line ${className}`}
      role="list"
    >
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

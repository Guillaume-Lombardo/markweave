"use client";

import Link from "next/link";
import Image from "next/image";
import {
  forwardRef,
  type ComponentPropsWithoutRef,
  type ReactNode,
  useEffect,
  useId,
  useRef,
} from "react";
import type { EffectiveUser } from "../src/auth/controller";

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
    | "Presentations"
    | "Composer"
    | "Convert"
    | "Password"
    | "Revert"
    | "Admin"
    | "Templates"
    | "Users"
    | "API tokens";
  nativeNavigation?: boolean;
  onLogout?: () => void;
  pending?: boolean;
  user?: EffectiveUser;
}) {
  const NavigationLink = nativeNavigation ? "a" : Link;
  return (
    <>
      <a className="sr-only focus:not-sr-only" href="#main">
        Skip to content
      </a>
      <header className="border-b bg-surface">
        <nav
          aria-label="Primary"
          className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 text-sm xl:flex-nowrap"
        >
          <span className="flex shrink-0 items-center gap-2">
            <Image
              src="/markweave-icon.svg"
              alt=""
              width={28}
              height={30}
              unoptimized
            />
            <span className="grid shrink-0 grid-cols-[auto_auto] leading-none font-semibold whitespace-nowrap">
              <span>Markw</span>
              <span>eave</span>
              <sub
                aria-label={`Version ${process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}`}
                className="static col-start-2 -mt-0.5 justify-self-center text-xs leading-none font-normal text-muted"
              >
                v{process.env.NEXT_PUBLIC_MARKWEAVE_VERSION}
              </sub>
            </span>
          </span>
          <div
            aria-label="Workspace"
            className="flex shrink-0 items-center gap-2 whitespace-nowrap"
            role="group"
          >
            <NavigationLink
              aria-current={
                ["Convert", "Presentations", "Revert"].includes(current)
                  ? "page"
                  : undefined
              }
              className="px-1 text-accent underline-offset-4 hover:underline aria-[current=page]:font-semibold aria-[current=page]:underline aria-[current=page]:decoration-2"
              href="/convert"
            >
              Convert
            </NavigationLink>
            <span aria-hidden="true" className="text-muted">
              |
            </span>
            {user && !user.password_change_required ? (
              <a
                aria-current={current === "Composer" ? "page" : undefined}
                className="px-1 text-accent underline-offset-4 hover:underline aria-[current=page]:font-semibold aria-[current=page]:underline aria-[current=page]:decoration-2"
                href="/composer"
              >
                Composer
              </a>
            ) : (
              <span aria-disabled="true" className="text-muted">
                Composer
              </span>
            )}
          </div>
          <NavigationLink
            aria-current={current === "Convert" ? "page" : undefined}
            className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
            href="/convert"
          >
            2docx
          </NavigationLink>
          {user && !user.password_change_required ? (
            <NavigationLink
              aria-current={current === "Composer" ? "page" : undefined}
              className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
              href="/composer/connections"
            >
              My connections
            </NavigationLink>
          ) : user ? (
            <span aria-disabled="true" className="text-muted">
              My connections
            </span>
          ) : null}
          {user && !user.password_change_required ? (
            <NavigationLink
              href="/presentations"
              aria-current={current === "Presentations" ? "page" : undefined}
              className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
            >
              2pptx
            </NavigationLink>
          ) : (
            <span aria-disabled="true" className="text-muted">
              2pptx
            </span>
          )}
          {user && !user.password_change_required ? (
            <NavigationLink
              aria-current={current === "Revert" ? "page" : undefined}
              aria-label="2md, Experimental"
              className="flex shrink-0 items-center gap-1 text-accent underline-offset-4 hover:underline"
              href="/revert"
            >
              2md
              <span aria-hidden="true" className="experimental-stamp">
                Experimental
              </span>
            </NavigationLink>
          ) : (
            <span
              aria-disabled="true"
              className="flex shrink-0 items-center gap-1 text-muted"
            >
              2md
              <span className="experimental-stamp">Experimental</span>
            </span>
          )}
          {user && !user.password_change_required ? (
            <NavigationLink
              aria-current={current === "Templates" ? "page" : undefined}
              className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
              href="/templates"
            >
              templates
            </NavigationLink>
          ) : (
            <span aria-disabled="true" className="text-muted">
              templates
            </span>
          )}
          {user?.role === "admin" && !user.password_change_required && (
            <NavigationLink
              aria-current={
                current === "Admin" || current === "Users" ? "page" : undefined
              }
              className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
              href="/admin"
            >
              Admin
            </NavigationLink>
          )}
          {user && !user.password_change_required && (
            <NavigationLink
              aria-current={current === "API tokens" ? "page" : undefined}
              className="whitespace-nowrap text-accent underline-offset-4 hover:underline"
              href="/tokens"
            >
              API tokens
            </NavigationLink>
          )}
          {user && (
            <div className="ml-auto flex shrink-0 items-center gap-2 whitespace-nowrap">
              <span
                aria-label={`${user.username} (${user.role === "admin" ? "Administrator" : "User"})`}
                className="flex max-w-48 items-center gap-1"
              >
                <span className="min-w-0 truncate" title={user.username}>
                  {user.username}
                </span>
                <span className="shrink-0">
                  ({user.role === "admin" ? "Administrator" : "User"})
                </span>
              </span>
              <button disabled={pending} onClick={onLogout} type="button">
                Sign out
              </button>
            </div>
          )}
        </nav>
      </header>
      <main className="mx-auto max-w-5xl space-y-6 p-6" id="main">
        {children}
      </main>
    </>
  );
}

export const TextField = forwardRef<
  HTMLInputElement,
  { label: string } & ComponentPropsWithoutRef<"input">
>(function TextField({ label, ...props }, ref) {
  const id = props.id ?? props.name;
  return (
    <label className="grid gap-2 font-medium" htmlFor={id}>
      {label}
      <input
        {...props}
        className="rounded-control border border-muted bg-surface px-3 py-2 font-normal"
        id={id}
        ref={ref}
      />
    </label>
  );
});

export function Alert({
  children,
  tone = "info",
}: {
  children: ReactNode;
  tone?: "danger" | "info";
}) {
  return (
    <div
      className={
        tone === "danger"
          ? "rounded-control border border-danger p-4 text-danger"
          : "rounded-control border border-accent p-4"
      }
      role="alert"
    >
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

export function Progress({ label, value }: { label: string; value: number }) {
  return (
    <label className="grid gap-2">
      {label}
      <progress className="w-full" max={100} value={value}>
        {value}%
      </progress>
    </label>
  );
}

export function Dialog({
  children,
  onClose,
  open,
  title,
}: {
  children: ReactNode;
  onClose: () => void;
  open: boolean;
  title: string;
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
      className="m-auto max-w-lg rounded-control bg-surface p-6 shadow-xl"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      ref={dialogRef}
    >
      <h2 className="text-xl font-semibold" id={titleId}>
        {title}
      </h2>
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
    <ul aria-label={label} className="divide-y divide-muted" role="list">
      {children}
    </ul>
  );
}

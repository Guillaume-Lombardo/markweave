"use client";

import Link from "next/link";
import {
  AccessDenied,
  AppShell,
  Chevron,
  ItemList,
} from "../../components/primitives";
import { Protected, useAuth } from "../../src/auth/context";

const sections = [
  [
    "Users and sessions",
    "Local accounts, session durations and API token policy",
    "/users",
  ],
  ["Templates", "Word and PowerPoint style references", "/templates"],
  [
    "Typed templates",
    "DOCX fields and versions for Composer",
    "/composer/fill-templates",
  ],
  [
    "LLM settings",
    "Approved destinations and Composer connections",
    "/admin/llm",
  ],
] as const;

export default function AdminPage() {
  return (
    <Protected>
      <AuthenticatedAdmin />
    </Protected>
  );
}

function AuthenticatedAdmin() {
  const { controller, state } = useAuth();
  if (state.phase !== "authenticated") return null;
  return (
    <AppShell
      current="Admin"
      onLogout={() => void controller.logout()}
      pending={state.pending}
      user={state.user}
    >
      {state.user.role === "admin" ? (
        <section className="grid gap-4">
          <h1>Administration</h1>
          <ItemList label="Administration sections">
            {sections.map(([title, meta, href]) => (
              <li key={href}>
                <Link
                  className="group flex items-center justify-between gap-4 px-4 py-3 hover:bg-subtle"
                  href={href}
                >
                  <span className="grid gap-1">
                    <span className="font-medium group-hover:text-accent">
                      {title}
                    </span>
                    <span className="text-[13px]/[18px] text-muted">
                      {meta}
                    </span>
                  </span>
                  <Chevron className="-rotate-90 text-muted group-hover:text-accent" />
                </Link>
              </li>
            ))}
          </ItemList>
        </section>
      ) : (
        <AccessDenied />
      )}
    </AppShell>
  );
}

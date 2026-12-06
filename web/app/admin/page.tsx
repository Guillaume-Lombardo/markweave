"use client";

import Link from "next/link";
import {
  AccessDenied,
  AppShell,
  ItemList,
  ListRow,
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
    "Typed filling templates",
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
              <ListRow
                key={href}
                title={
                  <Link className="group grid gap-1" href={href}>
                    <span className="flex items-center justify-between group-hover:text-accent">
                      {title}
                      <span aria-hidden="true">›</span>
                    </span>
                    <span className="text-[13px]/[18px] font-normal text-muted">
                      {meta}
                    </span>
                  </Link>
                }
              />
            ))}
          </ItemList>
        </section>
      ) : (
        <AccessDenied />
      )}
    </AppShell>
  );
}

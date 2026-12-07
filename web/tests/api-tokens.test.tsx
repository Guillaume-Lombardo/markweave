import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiTokensWorkspace } from "../src/auth/api-tokens";
import { ApiTransport } from "../src/api/transport";

const token = {
  id: "0123456789abcdef0123456789abcdef",
  owner_id: "d3c4d173-e199-41e6-bc36-26032f9e974c",
  name: "CI conversion",
  scopes: ["templates:write"],
  created_at: "2026-12-06T09:00:00Z",
  expires_at: "2027-01-05T09:00:00Z",
  last_used_at: null,
  revoked_at: null,
};

function response(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("API token settings", () => {
  it("uses the chosen preset, shows the token once, and removes it on revoke", async () => {
    let catalog: Array<
      typeof token | (Omit<typeof token, "revoked_at"> & { revoked_at: string })
    > = [];
    const secret = "mwk_0123456789abcdef0123456789abcdef_" + "x".repeat(43);
    const fetcher = vi.fn(
      async (_url: RequestInfo | URL, options?: RequestInit) => {
        if (options?.method === "POST") {
          catalog = [token];
          return response({ ...token, token: secret }, 201);
        }
        if (options?.method === "DELETE") {
          catalog = [{ ...token, revoked_at: "2026-12-06T09:01:00Z" }];
          return new Response(null, { status: 204 });
        }
        return response({
          enabled: true,
          maximum_lifetime_days: 90,
          tokens: catalog,
        });
      },
    );
    const user = userEvent.setup();
    const transport = new ApiTransport(
      fetcher,
      () => "__Host-md_converter_csrf=nonce",
    );
    render(
      <ApiTokensWorkspace
        admin={false}
        expire={vi.fn()}
        transport={transport}
      />,
    );

    await user.click(await screen.findByRole("button", { name: "New token" }));
    const name = await screen.findByRole("textbox", { name: "Token name" });
    expect(screen.queryByRole("checkbox", { name: "admin" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Template editing" }));
    expect(
      screen.getByRole("checkbox", { name: "templates:write" }),
    ).toBeChecked();
    await user.type(name, token.name);
    const expiry = screen.getByRole("spinbutton", { name: "Expires in days" });
    await user.clear(expiry);
    await user.type(expiry, "30");
    await user.click(screen.getByRole("button", { name: "Create token" }));
    expect(
      (
        (await screen.findByLabelText(
          "New token, shown once",
        )) as HTMLInputElement
      ).value === secret,
    ).toBe(true);
    expect(screen.getByRole("button", { name: "New token" })).toHaveAttribute(
      "data-variant",
      "secondary",
    );
    expect(screen.getByRole("button", { name: "Copy token" })).toHaveAttribute(
      "data-variant",
      "primary",
    );
    const settings = fetcher.mock.calls.find(
      ([, options]) => options?.method === "POST",
    )?.[1];
    expect(new Headers(settings?.headers).get("X-CSRF-Token")).toEqual("nonce");
    expect(JSON.parse(String(settings?.body))).toEqual({
      name: token.name,
      scopes: ["templates:write"],
      expires_in_days: 30,
    });
    const row = await screen.findByRole("listitem");
    await user.click(
      within(row).getByRole("button", { name: `Revoke ${token.name}` }),
    );
    const dialog = screen.getByRole("dialog", { name: "Revoke token?" });
    expect(
      within(dialog).getByRole("button", { name: "Cancel" }),
    ).toHaveFocus();
    expect(
      fetcher.mock.calls.some(([, options]) => options?.method === "DELETE"),
    ).toBe(false);
    await user.click(
      within(dialog).getByRole("button", { name: "Revoke token" }),
    );
    expect(await within(row).findByText(/^Revoked/)).toBeVisible();
    expect(screen.queryByLabelText("New token, shown once")).toBeNull();
  });

  it("expires the browser session after a 401", async () => {
    const transport = new ApiTransport(
      vi.fn(async () =>
        response(
          {
            error: {
              code: "AUTHENTICATION_REQUIRED",
              message: "Authentication is required.",
            },
          },
          401,
        ),
      ),
    );
    const expire = vi.fn();
    render(
      <ApiTokensWorkspace
        admin={false}
        expire={expire}
        transport={transport}
      />,
    );
    await vi.waitFor(() => expect(expire).toHaveBeenCalledOnce());
  });
});

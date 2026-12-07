import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import type { ReactNode } from "react";
import UsersPage from "../app/users/page";
import SessionPolicyPage from "../app/session-policy/page";
import { AuthProvider } from "../src/auth/context";
import { AuthController } from "../src/auth/controller";
import { ApiError, type ApiTransport } from "../src/api/transport";

const replace = vi.fn();
const redirect = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
  redirect: (path: string) => redirect(path),
}));
vi.mock("../src/admin/users", () => ({
  UsersWorkspace: ({
    settingsLinks,
    user,
  }: {
    settingsLinks: ReactNode;
    user: { role: string };
  }) => (
    <>
      <h1>Accounts workspace</h1>
      {user.role === "admin" && settingsLinks}
    </>
  ),
}));
vi.mock("../src/admin/session-policy", () => ({
  SessionPolicyWorkspace: ({
    expire,
    user,
  }: {
    expire: () => void;
    user: { role: string };
  }) => (
    <>
      <h2>Policy workspace</h2>
      <button type="button" onClick={expire}>
        Expire policy session ({user.role})
      </button>
    </>
  ),
}));

beforeEach(() => vi.clearAllMocks());

test.each(["admin", "user"])(
  "%s retains direct Users access and only administrators receive policy controls",
  async (role) => {
    const json = vi.fn().mockResolvedValue({
      active: true,
      effective_idle_minutes: 60,
      id: "00000000-0000-4000-8000-000000000001",
      password_change_required: false,
      role,
      username: "Account",
    });
    const controller = new AuthController({ json } as unknown as ApiTransport);
    const expire = vi.spyOn(controller, "expire");
    render(
      <AuthProvider controller={controller}>
        <UsersPage />
      </AuthProvider>,
    );
    expect(await screen.findByText("Accounts workspace")).toBeVisible();
    expect(screen.queryByText(/minutes of inactivity/)).toBeNull();
    if (role === "admin") {
      expect(
        screen.getByRole("link", { name: "Session policy" }),
      ).toHaveAttribute("href", "#session-policy");
      expect(
        screen.getByRole("link", { name: "API token policy" }),
      ).toHaveAttribute("href", "#api-token-policy");
      const primary = within(
        screen.getByRole("navigation", { name: "Primary" }),
      );
      const admin = primary.getByRole("link", { name: "Administration" });
      expect(admin).not.toHaveAttribute("aria-current");
      expect(admin).toHaveAttribute("href", "/admin");
      const breadcrumb = within(
        screen.getByRole("navigation", { name: "Breadcrumb" }),
      );
      expect(breadcrumb.getByText("Users and sessions")).toHaveAttribute(
        "aria-current",
        "page",
      );
      expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
      expect(screen.getByText("Policy workspace")).toBeVisible();
      expect(
        screen.getByRole("heading", { name: "API token policy" }),
      ).toBeVisible();
      fireEvent.click(
        screen.getByRole("button", { name: "Expire policy session (admin)" }),
      );
      expect(expire).toHaveBeenCalledOnce();
      await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
      expect(screen.queryByText("Policy workspace")).toBeNull();
    } else {
      expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
      expect(screen.queryByText("Session policy")).toBeNull();
      expect(screen.queryByText("Policy workspace")).toBeNull();
    }
  },
);

test("anonymous visitors must authenticate before viewing user settings", async () => {
  const json = vi
    .fn()
    .mockRejectedValue(new ApiError(401, "AUTHENTICATION_REQUIRED", "ignored"));
  const controller = new AuthController({ json } as unknown as ApiTransport);
  render(
    <AuthProvider controller={controller}>
      <UsersPage />
    </AuthProvider>,
  );
  await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  expect(screen.queryByText("Accounts workspace")).toBeNull();
  expect(screen.queryByText("Policy workspace")).toBeNull();
});

test("the former session policy URL redirects to the unified Users page", () => {
  SessionPolicyPage();
  expect(redirect).toHaveBeenCalledWith("/users");
});

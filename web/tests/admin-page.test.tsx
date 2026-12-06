import { render, screen, waitFor, within } from "@testing-library/react";
import AdminPage from "../app/admin/page";
import { AuthController } from "../src/auth/controller";
import { AuthProvider } from "../src/auth/context";
import type { ApiTransport } from "../src/api/transport";

const replace = vi.fn();
const usersMounted = vi.fn();
const policyMounted = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace }),
}));
vi.mock("../src/admin/users", () => ({
  UsersWorkspace: ({
    expire,
    headingLevel,
  }: {
    expire: () => void;
    headingLevel: "h2";
  }) => {
    usersMounted();
    const Heading = headingLevel;
    return (
      <>
        <Heading>Users</Heading>
        <button onClick={expire} type="button">
          Expire account session
        </button>
      </>
    );
  },
}));
vi.mock("../src/admin/session-policy", () => ({
  SessionPolicyWorkspace: ({ headingLevel }: { headingLevel: "h3" }) => {
    policyMounted();
    const Heading = headingLevel;
    return (
      <>
        <Heading>Session policy controls</Heading>
        <p>Embedded policy controls</p>
      </>
    );
  },
}));

function show(role: "admin" | "user", passwordChangeRequired = false) {
  const controller = new AuthController({
    json: vi.fn().mockResolvedValue({
      active: true,
      effective_idle_minutes: 30,
      id: "00000000-0000-4000-8000-000000000001",
      password_change_required: passwordChangeRequired,
      role,
      username: "Account",
    }),
  } as unknown as ApiTransport);
  render(
    <AuthProvider controller={controller}>
      <AdminPage />
    </AuthProvider>,
  );
  return controller;
}

beforeEach(() => vi.clearAllMocks());

test("administrator sees direct section links without mounting user or policy controls", async () => {
  show("admin");
  const links = within(
    await screen.findByRole("list", { name: "Administration sections" }),
  );
  expect(
    links.getByRole("link", { name: /Users and sessions/ }),
  ).toHaveAttribute("href", "/users");
  expect(links.getByRole("link", { name: /^Templates/ })).toHaveAttribute(
    "href",
    "/templates",
  );
  expect(
    links.getByRole("link", { name: /Typed filling templates/ }),
  ).toHaveAttribute("href", "/composer/fill-templates");
  expect(links.getByRole("link", { name: /LLM settings/ })).toHaveAttribute(
    "href",
    "/admin/llm",
  );
  expect(usersMounted).not.toHaveBeenCalled();
  expect(policyMounted).not.toHaveBeenCalled();
});

test.each(["user", "renewal"] as const)(
  "%s cannot mount administration controls",
  async (state) => {
    show(state === "user" ? "user" : "admin", state === "renewal");
    if (state === "renewal") {
      await waitFor(() =>
        expect(replace).toHaveBeenCalledWith("/change-password"),
      );
    } else {
      expect(
        await screen.findByText("Administrator access is required."),
      ).toBeVisible();
    }
    expect(screen.queryByText("Users and sessions")).toBeNull();
    expect(usersMounted).not.toHaveBeenCalled();
    expect(policyMounted).not.toHaveBeenCalled();
  },
);

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { TokenPolicy } from "../src/admin/token-policy";
import { ApiError, type ApiTransport } from "../src/api/transport";

test("the administrator token policy displays the server's value after mutation", async () => {
  const json = vi
    .fn()
    .mockResolvedValueOnce({ enabled: true, tokens: [] })
    .mockResolvedValueOnce({ enabled: false })
    .mockRejectedValueOnce(
      new ApiError(403, "ACCESS_DENIED", "The operation is forbidden."),
    );
  render(
    <TokenPolicy
      expire={vi.fn()}
      transport={{ json } as unknown as ApiTransport}
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Disable API tokens" }),
  );
  expect(json).toHaveBeenLastCalledWith(
    "/api/v1/admin/api-token-policy",
    expect.anything(),
    {
      method: "PUT",
      csrf: true,
      body: JSON.stringify({ enabled: false }),
    },
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Enable API tokens" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The operation is forbidden.",
  );
  expect(
    screen.getByRole("button", { name: "Enable API tokens" }),
  ).toBeEnabled();
});

test.each([401, 503])("the policy read handles status %s", async (status) => {
  const json = vi
    .fn()
    .mockRejectedValue(new ApiError(status, "UNAVAILABLE", "Request failed."));
  const expire = vi.fn();
  render(
    <TokenPolicy
      expire={expire}
      transport={{ json } as unknown as ApiTransport}
    />,
  );
  if (status === 401)
    await waitFor(() => expect(expire).toHaveBeenCalledOnce());
  else
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The API token policy could not be loaded.",
    );
  expect(screen.queryByRole("button")).toBeNull();
});

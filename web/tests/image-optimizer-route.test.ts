// @vitest-environment node
import { NextRequest } from "next/server";
import { proxy } from "../proxy";

test("the disabled image optimizer returns an empty hardened 404", async () => {
  const response = proxy(
    new NextRequest(
      "https://markweave.example/_next/image?url=%2Fmarkweave-logo.png&w=64&q=75",
      { headers: { Accept: "image/webp" } },
    ),
  );
  expect(response.status).toBe(404);
  expect(response.headers.get("cache-control")).toBe("no-store");
  expect(response.headers.get("referrer-policy")).toBe("same-origin");
  expect(response.headers.get("x-content-type-options")).toBe("nosniff");
  expect(response.headers.get("content-security-policy")).toBeNull();
  expect(await response.text()).toBe("");
});

test("the 404 uses the same referrer and sniffing policy as pages", () => {
  const image = proxy(
    new NextRequest("https://markweave.example/_next/image?url=%2Fa.png"),
  );
  const page = proxy(new NextRequest("https://markweave.example/convert"));
  for (const header of ["referrer-policy", "x-content-type-options"])
    expect(image.headers.get(header)).toBe(page.headers.get(header));
});

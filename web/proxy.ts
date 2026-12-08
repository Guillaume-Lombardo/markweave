import { randomBytes } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";

function policy(nonce: string, composerParent: boolean): string {
  return [
    "default-src 'none'",
    "base-uri 'none'",
    "object-src 'none'",
    "frame-ancestors 'none'",
    "form-action 'self'",
    `script-src 'nonce-${nonce}' 'strict-dynamic'`,
    `style-src 'self' 'nonce-${nonce}'`,
    "connect-src 'self'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "manifest-src 'self'",
    "worker-src 'none'",
    ...(composerParent ? ["frame-src 'self'"] : []),
  ].join("; ");
}

export function proxy(request: NextRequest) {
  // Avoid initializing Next.js's disk image cache for the disabled optimizer.
  if (request.nextUrl.pathname === "/_next/image")
    return new NextResponse(null, {
      status: 404,
      headers: {
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
      },
    });
  // The exact opaque child emits its own nonce and stricter isolated policy.
  if (request.nextUrl.pathname === "/composer-preview")
    return NextResponse.next();
  const nonce = randomBytes(18).toString("base64");
  const csp = policy(nonce, request.nextUrl.pathname === "/composer");
  const requestHeaders = new Headers(request.headers);
  requestHeaders.set("x-nonce", nonce);
  requestHeaders.set("Content-Security-Policy", csp);
  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Cache-Control", "no-store");
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Referrer-Policy", "same-origin");
  response.headers.set("X-Content-Type-Options", "nosniff");
  return response;
}

export const config = {
  matcher: ["/((?!_next/static).*)"],
};

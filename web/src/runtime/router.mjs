import { readFileSync } from "node:fs";
import {
  createServer as createHttpServer,
  request as sendHttp,
} from "node:http";
import {
  createServer as createHttpsServer,
  request as sendHttps,
} from "node:https";
import { parsePublicBasePath, stripBasePath } from "./base-path.mjs";

export const HSTS = "max-age=31536000";
export const PERMISSIONS_POLICY =
  "camera=(), geolocation=(), microphone=(), payment=(), usb=()";

const exactOperations = new Set([
  "/health/live",
  "/health/ready",
  "/metrics",
  "/docs",
  "/redoc",
  "/openapi.json",
]);
const hopByHop = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

export function normalizeRequestTarget(requestTarget) {
  const separator = requestTarget.indexOf("?");
  const rawPath =
    separator < 0 ? requestTarget : requestTarget.slice(0, separator);
  const query = separator < 0 ? "" : requestTarget.slice(separator);
  let decoded = decodeURIComponent(rawPath);
  const encodedPathSeparator = /%(?:2f|5c)/i.test(decoded);
  const encodedDotSegment = decoded.split(/[\\/]/).some((part) => {
    const dotsDecoded = part.replaceAll(/%2e/gi, ".");
    return /%2e/i.test(part) && (dotsDecoded === "." || dotsDecoded === "..");
  });
  if (encodedPathSeparator || encodedDotSegment)
    throw new URIError("Nested path control encoding");
  decoded = decoded.replaceAll("\\", "/");
  const parts = [];
  for (const part of decoded.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") parts.pop();
    else parts.push(part);
  }
  const path = `/${parts.join("/")}`;
  const encodedPath = `/${parts.map((part) => encodeURIComponent(part)).join("/")}`;
  return { encodedPath, path, query, requestTarget: `${encodedPath}${query}` };
}

/**
 * Map a normalized request to its application path and upstream target.
 *
 * A reverse proxy may forward the public prefix or strip it, so a path inside
 * the prefix loses it and any other path is already an application path.
 * Both upstreams then receive the prefixed form: Next.js serves the prefix as
 * its base path, and FastAPI uses it as the ASGI root path.
 */
export function prefixedTarget(normalized, basePath) {
  if (!basePath)
    return { path: normalized.path, requestTarget: normalized.requestTarget };
  const path = stripBasePath(normalized.path, basePath) ?? normalized.path;
  const encodedPath =
    stripBasePath(normalized.encodedPath, basePath) ?? normalized.encodedPath;
  // Next.js redirects the prefix with a trailing slash to the bare prefix.
  const upstreamPath = encodedPath === "/" ? "" : encodedPath;
  return {
    path,
    requestTarget: `${basePath}${upstreamPath}${normalized.query}`,
  };
}

export function selectUpstream(path) {
  const lower = path.toLowerCase();
  if (lower === "/_frontend/health" || lower.startsWith("/_frontend/health/"))
    return "deny";
  if (
    path === "/api/v1" ||
    path.startsWith("/api/v1/") ||
    exactOperations.has(path) ||
    path.startsWith("/docs/")
  )
    return "backend";
  return "frontend";
}

function validatedOrigin(value, name) {
  const origin = new URL(value);
  if (
    !["http:", "https:"].includes(origin.protocol) ||
    origin.username ||
    origin.password ||
    origin.pathname !== "/" ||
    origin.search ||
    origin.hash
  )
    throw new Error(
      `${name} must be an HTTP(S) origin without credentials or a path`,
    );
  return origin;
}

function requestHeaders(incoming, frontend) {
  const headers = { ...incoming.headers };
  // Node's normalized headers discard duplicate Authorization values by default.
  // FastAPI must see every credential so it can reject an ambiguous request.
  if (!frontend && incoming.headersDistinct.authorization)
    headers.authorization = incoming.headersDistinct.authorization;
  for (const name of Object.keys(headers))
    if (
      hopByHop.has(name) ||
      name === "forwarded" ||
      name.startsWith("x-forwarded-") ||
      (frontend && (name === "cookie" || name === "authorization"))
    )
      delete headers[name];
  return headers;
}

function securityHeaders(response, secure) {
  if (!secure) return;
  response.setHeader("Strict-Transport-Security", HSTS);
  response.setHeader("Permissions-Policy", PERMISSIONS_POLICY);
}

function empty(response, status, secure) {
  response.statusCode = status;
  response.setHeader("Content-Length", "0");
  securityHeaders(response, secure);
  response.end();
}

function rejectMalformedRequest(socket, secure) {
  if (!socket.writable || socket.destroyed) return;
  const headers = [
    "HTTP/1.1 431 Request Header Fields Too Large",
    "Connection: close",
    "Content-Length: 0",
  ];
  if (secure) {
    headers.push(`Strict-Transport-Security: ${HSTS}`);
    headers.push(`Permissions-Policy: ${PERMISSIONS_POLICY}`);
  }
  socket.end(`${headers.join("\r\n")}\r\n\r\n`);
}

/**
 * @param {{
 *   backend: string,
 *   basePath?: string,
 *   frontend: string,
 *   maxRequestBytes?: number,
 *   publicHosts: string[],
 *   tls?: import("node:https").ServerOptions,
 *   upstreamTimeoutMs?: number,
 * }} options
 */
export function createProductionRouter({
  backend,
  basePath = "",
  frontend,
  maxRequestBytes = Number.MAX_SAFE_INTEGER,
  publicHosts,
  tls = undefined,
  upstreamTimeoutMs = 30_000,
}) {
  const destinations = {
    backend: validatedOrigin(backend, "backend"),
    frontend: validatedOrigin(frontend, "frontend"),
  };
  if (!Number.isSafeInteger(maxRequestBytes) || maxRequestBytes < 1)
    throw new Error("maxRequestBytes must be a positive safe integer");
  if (!Number.isSafeInteger(upstreamTimeoutMs) || upstreamTimeoutMs < 1)
    throw new Error("upstreamTimeoutMs must be a positive safe integer");
  if (parsePublicBasePath(basePath) !== basePath)
    throw new Error("basePath must be a valid public base path");
  if (!Array.isArray(publicHosts) || publicHosts.length === 0)
    throw new Error("at least one public host is required");
  const allowedHosts = new Set(
    publicHosts.map((host) => {
      if (!host || /[\s/]/u.test(host)) throw new Error("invalid public host");
      return host.toLowerCase();
    }),
  );
  const secure = tls !== undefined;
  const handler = (clientRequest, clientResponse) => {
    if (
      !clientRequest.headers.host ||
      !allowedHosts.has(clientRequest.headers.host.toLowerCase())
    ) {
      empty(clientResponse, 421, secure);
      return;
    }
    let normalized;
    try {
      normalized = prefixedTarget(
        normalizeRequestTarget(clientRequest.url),
        basePath,
      );
    } catch {
      empty(clientResponse, 400, secure);
      return;
    }
    const selected = selectUpstream(normalized.path);
    if (selected === "deny") {
      empty(clientResponse, 404, secure);
      return;
    }
    const destination = destinations[selected];
    const failUpstream = () => {
      if (clientResponse.destroyed || clientResponse.writableEnded) return;
      if (clientResponse.headersSent) clientResponse.destroy();
      else empty(clientResponse, 502, secure);
    };
    let upstream;
    let upstreamResponse;
    let requestBodyAccepted = false;
    let responseForwarded = false;
    // An upstream that answers before the request body ends no longer needs
    // the rest of it, and Node may never emit `drain` for that request again.
    // Keep counting the client body so the ceiling still wins, but stop
    // forwarding it, suspend the upstream timeout while waiting for the
    // client, never time out a response that is already complete, and never
    // reuse the half-written upstream connection.
    let upstreamBodyAbandoned = false;
    const upstreamFinished = () =>
      upstreamBodyAbandoned && upstreamResponse?.complete === true;
    const forwardUpstreamResponse = () => {
      if (
        !requestBodyAccepted ||
        !upstreamResponse ||
        responseForwarded ||
        clientResponse.destroyed ||
        clientResponse.writableEnded
      )
        return;
      responseForwarded = true;
      for (
        let index = 0;
        index < upstreamResponse.rawHeaders.length;
        index += 2
      ) {
        const name = upstreamResponse.rawHeaders[index];
        const lowerName = name.toLowerCase();
        const value = upstreamResponse.rawHeaders[index + 1];
        if (
          hopByHop.has(lowerName) ||
          lowerName === "strict-transport-security" ||
          lowerName === "permissions-policy" ||
          (selected === "frontend" && lowerName === "set-cookie")
        )
          continue;
        clientResponse.appendHeader(name, value);
      }
      securityHeaders(clientResponse, secure);
      clientResponse.writeHead(upstreamResponse.statusCode ?? 502);
      upstreamResponse.pipe(clientResponse);
      if (upstreamBodyAbandoned) {
        upstream.setTimeout(upstreamTimeoutMs);
        upstreamResponse.once("end", () => upstream.destroy());
      }
    };
    try {
      upstream = (destination.protocol === "https:" ? sendHttps : sendHttp)(
        {
          headers: requestHeaders(clientRequest, selected === "frontend"),
          hostname: destination.hostname,
          method: clientRequest.method,
          path: normalized.requestTarget,
          port: destination.port,
          protocol: destination.protocol,
        },
        (response) => {
          upstreamResponse = response;
          upstreamResponse.pause();
          upstreamResponse.on("aborted", failUpstream);
          upstreamResponse.on("error", failUpstream);
          upstreamResponse.setTimeout(upstreamTimeoutMs, () => {
            if (upstreamFinished()) return;
            upstreamResponse.destroy(new Error("upstream response timed out"));
          });
          if (!requestBodyAccepted) {
            upstreamBodyAbandoned = true;
            upstream.setTimeout(0);
            clientRequest.resume();
          }
          forwardUpstreamResponse();
        },
      );
      clientRequest.on("aborted", () => upstream.destroy());
      clientRequest.on("error", () => upstream.destroy());
      clientResponse.on("close", () => {
        if (clientResponse.writableEnded) return;
        upstream.destroy();
        upstreamResponse?.destroy();
      });
      upstream.setTimeout(upstreamTimeoutMs, () => {
        if (upstreamFinished()) return;
        upstream.destroy(new Error("upstream request timed out"));
      });
      let receivedBytes = 0;
      let rejected = false;
      clientRequest.on("data", (chunk) => {
        if (rejected) return;
        receivedBytes += chunk.length;
        if (receivedBytes > maxRequestBytes) {
          rejected = true;
          upstream.destroy();
          empty(clientResponse, 413, secure);
          return;
        }
        if (upstreamBodyAbandoned) return;
        if (!upstream.write(chunk)) clientRequest.pause();
      });
      upstream.on("drain", () => clientRequest.resume());
      clientRequest.on("end", () => {
        if (!rejected) {
          requestBodyAccepted = true;
          if (!upstreamBodyAbandoned) upstream.end();
          forwardUpstreamResponse();
        }
      });
    } catch {
      failUpstream();
      return;
    }
    upstream.on("error", () => {
      if (!upstreamFinished()) failUpstream();
    });
  };
  const options = { maxHeaderSize: 16_384 };
  const server = secure
    ? createHttpsServer({ ...options, ...tls }, handler)
    : createHttpServer(options, handler);
  server.on("clientError", (_error, socket) =>
    rejectMalformedRequest(socket, secure),
  );
  return server;
}

export function loadTls(certFile, keyFile) {
  if (!certFile && !keyFile) return undefined;
  if (!certFile || !keyFile)
    throw new Error(
      "ROUTER_TLS_CERT_FILE and ROUTER_TLS_KEY_FILE must be set together",
    );
  return { cert: readFileSync(certFile), key: readFileSync(keyFile) };
}

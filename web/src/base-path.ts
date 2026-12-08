/**
 * The public path prefix of this build, such as "/markweave", or "" at the
 * root. The root build inlines "" and the prefixed build inlines a placeholder
 * that the frontend server replaces before Next.js starts.
 */
export const BASE_PATH: string =
  process.env.NEXT_PUBLIC_MARKWEAVE_BASE_PATH ?? "";

/** Return the browser URL of an absolute application path. */
export function withBasePath(path: `/${string}`, basePath = BASE_PATH): string {
  return `${basePath}${path}`;
}

/**
 * Return the application path of a same-origin browser path, or `undefined`
 * when the path lies outside the prefix.
 */
export function withoutBasePath(
  path: string,
  basePath = BASE_PATH,
): string | undefined {
  if (!basePath) return path;
  if (path === basePath) return "/";
  if (path.startsWith(`${basePath}/`)) return path.slice(basePath.length);
  return undefined;
}

/**
 * The JavaScript-readable CSRF cookie. A `__Host-` cookie requires `Path=/`,
 * so a prefixed deployment scopes the `__Secure-` variant to its prefix.
 */
export function csrfCookieName(basePath = BASE_PATH): string {
  return basePath ? "__Secure-md_converter_csrf" : "__Host-md_converter_csrf";
}

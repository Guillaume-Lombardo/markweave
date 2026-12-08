import {
  lstat,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  readlink,
  rename,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

/** The setting operators use to publish Markweave below a path prefix. */
export const BASE_PATH_SETTING = "MARKWEAVE_PUBLIC_BASE_PATH";

/** The build-time prefix of the second Next.js build, replaced at startup. */
export const BASE_PATH_PLACEHOLDER = "/__markweave_base_path_placeholder__";

/** The distribution directory of the placeholder build inside the image. */
export const BASE_PATH_DIST_DIR = ".next-base-path";

/** The fixed tmpfs directory that holds the materialized prefixed build. */
export const MATERIALIZED_DIRECTORY = "markweave-web-base-path";

const MAX_BASE_PATH_LENGTH = 128;
const BASE_PATH_PATTERN = /^(?:\/[A-Za-z0-9_-]+)+$/u;

// First path segments that the application itself serves at the root. A
// prefix starting with one of them would make an unprefixed request from a
// prefix-stripping proxy ambiguous, so the router could not tell them apart.
// Keep this list identical to RESERVED_BASE_PATH_SEGMENTS in
// src/markweave/public_base_path.py; tests compare both with the routes.
export const RESERVED_BASE_PATH_SEGMENTS = Object.freeze([
  "_frontend",
  "_next",
  "admin",
  "api",
  "change-password",
  "composer",
  "composer-preview",
  "convert",
  "docs",
  "fonts",
  "foundation-error",
  "foundation-response",
  "health",
  "login",
  "metrics",
  "presentations",
  "redoc",
  "revert",
  "session-policy",
  "templates",
  "tokens",
  "users",
]);

/**
 * Validate the public path prefix and return it, or "" for a root deployment.
 *
 * @param {string | undefined} value
 * @returns {string}
 */
export function parsePublicBasePath(value) {
  if (value === undefined || value === "") return "";
  const invalid = (reason) =>
    new Error(`${BASE_PATH_SETTING} ${reason}; for example /markweave`);
  if (value.length > MAX_BASE_PATH_LENGTH)
    throw invalid(`must be at most ${MAX_BASE_PATH_LENGTH} characters`);
  if (!value.startsWith("/")) throw invalid("must start with /");
  if (value.endsWith("/")) throw invalid("must not end with /");
  if (!BASE_PATH_PATTERN.test(value))
    throw invalid(
      "may contain only /-separated segments of letters, digits, '-', and '_', with no '..', query, or fragment",
    );
  const first = value.split("/", 2)[1].toLowerCase();
  if (RESERVED_BASE_PATH_SEGMENTS.includes(first))
    throw invalid(`must not start with the application path /${first}`);
  // Any segment holding the placeholder would survive the build rewrite.
  if (value.toLowerCase().includes(BASE_PATH_PLACEHOLDER.slice(1)))
    throw invalid("must not contain the build placeholder");
  return value;
}

/**
 * Remove the prefix from a normalized absolute path.
 *
 * Returns the application path for the prefix itself or any descendant, and
 * `undefined` when the path lies outside the prefix.
 *
 * @param {string} path
 * @param {string} basePath
 * @returns {string | undefined}
 */
export function stripBasePath(path, basePath) {
  if (!basePath) return path;
  if (path === basePath) return "/";
  if (path.startsWith(`${basePath}/`)) return path.slice(basePath.length);
  return undefined;
}

const placeholderBytes = Buffer.from(BASE_PATH_PLACEHOLDER.slice(1));

/**
 * Replace every placeholder prefix in one build file.
 *
 * Next.js writes the build prefix as a plain path, as a regular expression
 * with escaped slashes, and as that expression inside a JSON string. The
 * prefix contains only letters, digits, '-', '_' and '/', so the slash is the
 * only character that each form escapes.
 *
 * @param {string} text
 * @param {string} basePath
 * @returns {string}
 */
export function replaceBasePathPlaceholder(text, basePath) {
  const name = BASE_PATH_PLACEHOLDER.slice(1);
  return text
    .replaceAll(`\\\\/${name}`, basePath.replaceAll("/", "\\\\/"))
    .replaceAll(`\\/${name}`, basePath.replaceAll("/", "\\/"))
    .replaceAll(`/${name}`, basePath);
}

// Node.js resolves a linked module to its real path and then loads relative
// imports beside it, so every server module must be a real tmpfs file for its
// imports to reach the rewritten chunks. Browser assets are only read.
function mustCopy(relativePath) {
  return (
    !relativePath.startsWith("static/") && /\.[cm]?js$/u.test(relativePath)
  );
}

async function materializeEntry(source, target, relativePath, basePath) {
  const status = await lstat(source);
  if (status.isSymbolicLink()) {
    await symlink(await readlink(source), target);
    return;
  }
  if (status.isDirectory()) {
    await mkdir(target, { mode: 0o700 });
    for (const name of await readdir(source))
      await materializeEntry(
        join(source, name),
        join(target, name),
        relativePath ? `${relativePath}/${name}` : name,
        basePath,
      );
    return;
  }
  if (!status.isFile()) throw new Error(`Unexpected build entry ${source}`);
  const bytes = await readFile(source);
  if (!bytes.includes(placeholderBytes)) {
    if (mustCopy(relativePath))
      await writeFile(target, bytes, { flag: "wx", mode: 0o400 });
    // Other unchanged files stay on the read-only image filesystem.
    else await symlink(source, target);
    return;
  }
  const text = bytes.toString("utf8");
  if (Buffer.from(text, "utf8").compare(bytes) !== 0)
    throw new Error(`Build file ${source} is not UTF-8 text`);
  const rewritten = replaceBasePathPlaceholder(text, basePath);
  if (rewritten.includes(BASE_PATH_PLACEHOLDER.slice(1)))
    throw new Error(`Build file ${source} keeps an unexpected placeholder`);
  await writeFile(target, rewritten, { flag: "wx", mode: 0o400 });
}

const linkedProjectEntries = [
  "next.config.ts",
  "node_modules",
  "package.json",
  "project-version.mjs",
  "public",
];

/**
 * Materialize the placeholder build for one prefix in the writable tmpfs.
 *
 * The image filesystem stays read-only. Files that contain the build
 * placeholder are rewritten and server modules are copied; every other file
 * is a symbolic link to the image copy. The linked node_modules directory
 * lets the copied server modules load their dependencies from the image.
 *
 * @param {string} appRoot the read-only frontend application directory
 * @param {string} basePath a value returned by parsePublicBasePath
 * @param {{ temporaryRoot?: string }} [options]
 * @returns {Promise<string>} the materialized application directory
 */
export async function materializeBasePathBuild(
  appRoot,
  basePath,
  options = {},
) {
  if (!basePath) throw new Error("A non-empty base path is required");
  const temporaryRoot = options.temporaryRoot ?? tmpdir();
  const destination = join(temporaryRoot, MATERIALIZED_DIRECTORY);
  const staging = await mkdtemp(join(temporaryRoot, "markweave-web-staging-"));
  try {
    await materializeEntry(
      join(appRoot, BASE_PATH_DIST_DIR),
      join(staging, BASE_PATH_DIST_DIR),
      "",
      basePath,
    );
    for (const name of linkedProjectEntries)
      await symlink(join(appRoot, name), join(staging, name));
    // A Kubernetes emptyDir can keep the previous copy across restarts.
    await rm(destination, { recursive: true, force: true });
    await rename(staging, destination);
  } catch (error) {
    await rm(staging, { recursive: true, force: true });
    throw error;
  }
  return destination;
}

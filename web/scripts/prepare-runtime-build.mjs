import { readFile, readdir, rm, symlink, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { runtimePreviewManifest } from "../src/runtime/next-keys.mjs";

const root = resolve(process.argv[2] ?? join(import.meta.dirname, "../.next"));
const previewPath = join(root, "server/preview-props.json");
const prerenderPath = join(root, "prerender-manifest.json");
const actionsPath = join(root, "server/server-reference-manifest.json");
const readJson = async (path) => JSON.parse(await readFile(path, "utf8"));
const preview = await readJson(previewPath);
const prerender = await readJson(prerenderPath);
const actions = await readJson(actionsPath);

const buildKeys = [
  preview.previewModeId,
  preview.previewModeSigningKey,
  preview.previewModeEncryptionKey,
  actions.encryptionKey,
];
if (buildKeys.some((key) => typeof key !== "string" || key.length < 32))
  throw new Error("Unexpected Next.js build manifest key layout");

// Next.js 16.5 Node runtimes read preview-props.json separately. Keep the
// prerender routes and the Server Action IDs, and remove their build-time keys.
delete prerender.preview;
delete actions.encryptionKey;
await writeFile(prerenderPath, JSON.stringify(prerender));
const actionJson = JSON.stringify(actions);
await writeFile(actionsPath, actionJson);
await writeFile(
  join(root, "server/server-reference-manifest.js"),
  `self.__RSC_SERVER_MANIFEST=${JSON.stringify(actionJson)}`,
);
await rm(previewPath);
await symlink(runtimePreviewManifest, previewPath);
await rm(join(root, "cache"), { recursive: true, force: true });

// Detect additional copies when a Next.js upgrade changes the output layout.
for (const file of await readdir(root, {
  recursive: true,
  withFileTypes: true,
})) {
  if (!file.isFile()) continue;
  const bytes = await readFile(join(file.parentPath, file.name));
  if (buildKeys.some((key) => bytes.includes(key)))
    throw new Error(`Next.js build key remains in ${file.name}`);
}

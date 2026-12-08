import { spawnSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import {
  BASE_PATH_DIST_DIR,
  BASE_PATH_PLACEHOLDER,
} from "../src/runtime/base-path.mjs";

// Build the second Next.js variant whose prefix the frontend server replaces
// at startup when MARKWEAVE_PUBLIC_BASE_PATH is set.
// Next.js adds its distribution directory to these tracked files; restore them.
const tracked = ["../tsconfig.json", "../next-env.d.ts"].map(
  (path) => new URL(path, import.meta.url),
);
const originals = tracked.map((path) => readFileSync(path));
const nextBin = createRequire(import.meta.url).resolve("next/dist/bin/next");
let result;
try {
  result = spawnSync(process.execPath, [nextBin, "build"], {
    cwd: new URL("..", import.meta.url),
    env: {
      ...process.env,
      MARKWEAVE_NEXT_BASE_PATH: BASE_PATH_PLACEHOLDER,
      MARKWEAVE_NEXT_DIST_DIR: BASE_PATH_DIST_DIR,
    },
    stdio: "inherit",
  });
} finally {
  tracked.forEach((path, index) => writeFileSync(path, originals[index]));
}
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;

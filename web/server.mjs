import next from "next";
import {
  BASE_PATH_DIST_DIR,
  BASE_PATH_SETTING,
  materializeBasePathBuild,
  parsePublicBasePath,
} from "./src/runtime/base-path.mjs";
import { initializeNextKeys } from "./src/runtime/next-keys.mjs";
import {
  closeWithin,
  createBuildIntegrity,
  createPageServer,
  createProbeServer,
} from "./src/runtime/server.mjs";

const host = process.env.HOSTNAME || "0.0.0.0";
const pagePort = Number.parseInt(process.env.PORT || "3000", 10);
const probePort = Number.parseInt(process.env.PROBE_PORT || "3001", 10);
const state = { draining: false, ready: async () => false };
// The root build serves an empty prefix. Any other prefix uses the placeholder
// build, rewritten once into the writable tmpfs before Next.js starts.
const basePath = parsePublicBasePath(process.env[BASE_PATH_SETTING]);
const distDir = basePath ? BASE_PATH_DIST_DIR : ".next";
const dir = basePath
  ? await materializeBasePathBuild(import.meta.dirname, basePath)
  : import.meta.dirname;
delete process.env.MARKWEAVE_NEXT_BASE_PATH;
delete process.env.MARKWEAVE_NEXT_DIST_DIR;
if (basePath) {
  process.env.MARKWEAVE_NEXT_BASE_PATH = basePath;
  process.env.MARKWEAVE_NEXT_DIST_DIR = distDir;
}
await initializeNextKeys(dir, distDir);
const app = next({
  dev: false,
  dir,
  hostname: host,
  port: pagePort,
});
await app.prepare();
state.ready = await createBuildIntegrity(dir, { basePath, distDir });

const page = createPageServer(app.getRequestHandler());
const probe = createProbeServer(state);
page.server.listen(pagePort, host);
probe.listen(probePort, host);

let stopping = false;
async function stop() {
  if (stopping) return;
  stopping = true;
  state.draining = true;
  page.admission.drain();
  const result = await closeWithin([page.server, probe]);
  process.exitCode = result === "closed" ? 0 : 1;
}
process.on("SIGTERM", stop);
process.on("SIGINT", stop);

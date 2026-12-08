import type { NextConfig } from "next";
import { resolve } from "node:path";
import { readProjectVersion } from "./project-version.mjs";

// The image contains a root build and a build whose prefix is a placeholder.
// web/server.mjs selects one from MARKWEAVE_PUBLIC_BASE_PATH and sets these
// private variables; operators never set them directly.
const basePath = process.env.MARKWEAVE_NEXT_BASE_PATH || "";
const distDir = process.env.MARKWEAVE_NEXT_DIST_DIR || ".next";

const nextConfig: NextConfig = {
  ...(basePath ? { basePath } : {}),
  distDir,
  env: {
    NEXT_PUBLIC_MARKWEAVE_BASE_PATH: basePath,
    NEXT_PUBLIC_MARKWEAVE_VERSION: readProjectVersion(),
  },
  images: { unoptimized: true },
  poweredByHeader: false,
  productionBrowserSourceMaps: false,
  reactStrictMode: true,
  turbopack: { root: resolve(import.meta.dirname, "..") },
  // The root build type-checks the same sources before the placeholder build.
  typescript: { ignoreBuildErrors: distDir !== ".next" },
};

export default nextConfig;

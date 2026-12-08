import { hkdfSync, randomBytes } from "node:crypto";
import { mkdtemp, readlink, rename, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

export const runtimePreviewManifest = join(
  tmpdir(),
  "markweave-next-preview-props.json",
);

export async function initializeNextKeys(root, distDir = ".next") {
  const manifest = join(root, distDir, "server/preview-props.json");
  // Local production builds keep their original, regular Next.js manifest.
  const target = await readlink(manifest).catch((error) => {
    if (error.code === "EINVAL") return undefined;
    throw error;
  });
  if (target === undefined) return;
  if (target !== runtimePreviewManifest)
    throw new Error(
      "The Next.js preview manifest does not match TMPDIR. Set TMPDIR=/tmp and use the preview manifest symlink shipped in the frontend image.",
    );

  const supplied = process.env.MARKWEAVE_FRONTEND_KEY;
  const seed =
    supplied === undefined ? randomBytes(32) : Buffer.from(supplied, "base64");
  if (
    seed.length !== 32 ||
    (supplied !== undefined && seed.toString("base64") !== supplied)
  )
    throw new Error(
      "MARKWEAVE_FRONTEND_KEY must be 32 bytes encoded as standard Base64",
    );
  delete process.env.MARKWEAVE_FRONTEND_KEY;

  const derive = (label, length = 32) =>
    Buffer.from(
      hkdfSync("sha256", seed, "", `markweave/next/${label}`, length),
    );
  const preview = {
    previewModeId: derive("preview-id", 16).toString("hex"),
    previewModeSigningKey: derive("preview-signing").toString("hex"),
    previewModeEncryptionKey: derive("preview-encryption").toString("hex"),
  };
  // The target may outlive a process restart on a Kubernetes emptyDir.
  const directory = await mkdtemp(join(tmpdir(), "markweave-next-"));
  const temporary = join(directory, "preview-props.json");
  try {
    await writeFile(temporary, JSON.stringify(preview), {
      mode: 0o600,
      flag: "wx",
    });
    await rename(temporary, target);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
  process.env.NEXT_SERVER_ACTIONS_ENCRYPTION_KEY =
    derive("server-actions").toString("base64");
}

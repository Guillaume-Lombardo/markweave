import { withBasePath } from "../../src/base-path";
import { randomBytes } from "node:crypto";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export function GET(): Response {
  const nonce = randomBytes(18).toString("base64");
  const assets = withBasePath("/composer-preview");
  const policy = [
    "default-src 'none'",
    "base-uri 'none'",
    "object-src 'none'",
    "frame-ancestors 'self'",
    "sandbox allow-scripts",
    "frame-src 'none'",
    "form-action 'none'",
    `script-src 'nonce-${nonce}'`,
    "style-src 'unsafe-inline'",
    "connect-src 'none'",
    "img-src data: blob:",
    "font-src data: blob:",
    "worker-src 'none'",
    "manifest-src 'none'",
  ].join("; ");
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Document preview</title><style>
    html,body{margin:0;background:#efede7;color:#1d2838;font-family:system-ui,sans-serif}
    #viewport{height:100vh;overflow:auto;overscroll-behavior:contain}
    #document{width:max-content;min-width:100%;margin:0 auto;padding:20px;box-sizing:border-box}
    #document a{pointer-events:none;text-decoration:none;color:inherit}
    #document img{max-width:100%}
    #document:has(.docx-wrapper){padding:0}
    #document .docx-wrapper{background:transparent;padding:16px}
    /* Word defaults for documents that omit section size or margins. */
    .docx-wrapper>section.docx{width:612pt;min-height:792pt;padding:72pt}
    #document .docx-wrapper>section.docx{box-shadow:0 1px 2px rgb(27 33 37/.12),0 0 0 1px #dcd8ce;margin-bottom:16px}
    #slide-controls{display:none;align-items:end;justify-content:center;flex-wrap:wrap;gap:8px;padding:12px}
    #slide-controls [data-variant="secondary"]{min-height:32px;border:1px solid #827d70;border-radius:6px;background:#fff;color:#1b2125;padding:4px 10px;font:500 14px/20px system-ui,sans-serif;cursor:pointer}
    #slide-controls [data-variant="secondary"]:hover:not(:disabled){background:#efede7}
    #slide-controls button:disabled{opacity:.6;cursor:default}
    #slide-controls button:focus-visible{outline:2px solid #1d548c;outline-offset:2px}
    #slide-thumbnails{display:none;gap:10px;overflow:auto;padding:12px;justify-content:center}
    .slide-thumbnail{width:138px;height:94px;flex:none;overflow:hidden;border:1px solid #8d99aa;border-radius:5px;background:#fff;padding:3px;text-align:left;cursor:pointer}
    .slide-thumbnail[aria-current="page"]{outline:2px solid #315eaa}
    .thumbnail-render{width:1058px;height:596px;transform:scale(.12);transform-origin:top left;pointer-events:none}
    .preview-error{padding:24px;max-width:42rem;margin:auto}
    /* Dark mat from the app's dark tokens; document pages stay white. */
    @media (prefers-color-scheme:dark){
      html{color-scheme:dark}
      html,body{background:#20252a;color:#e8e6e1}
      #document .docx-wrapper>section.docx{box-shadow:0 1px 3px rgb(0 0 0/.5),0 0 0 1px #3a424a}
      #slide-controls [data-variant="secondary"]{border-color:#68727b;background:#181c1f;color:#e8e6e1}
      #slide-controls [data-variant="secondary"]:hover:not(:disabled){background:#2a3036}
      #slide-controls button:focus-visible{outline-color:#6ea6dd}
      .slide-thumbnail{border-color:#68727b}
      .slide-thumbnail[aria-current="page"]{outline-color:#6ea6dd}
    }
  </style></head><body><main id="viewport"><div id="document"></div><nav id="slide-controls" aria-label="Presentation slides"><button data-variant="secondary" id="previous-slide" type="button">Previous slide</button><span id="slide-position"></span><button data-variant="secondary" id="next-slide" type="button">Next slide</button></nav><nav id="slide-thumbnails" aria-label="Nearby slide thumbnails"></nav></main>
    <script nonce="${nonce}" src="${assets}/jszip.js"></script>
    <script nonce="${nonce}" src="${assets}/docx.js"></script>
    <script nonce="${nonce}" src="${assets}/pptx.js"></script>
    <script nonce="${nonce}" src="${assets}/frame-client.js"></script>
  </body></html>`;
  return new Response(html, {
    headers: {
      "Cache-Control": "no-store",
      "Content-Security-Policy": policy,
      "Content-Type": "text/html; charset=utf-8",
      "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

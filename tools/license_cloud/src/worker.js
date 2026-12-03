// Cloudflare Worker entry for the cloud License Issuer. See README.md.
import { createHandler } from "./app.js";
import pageHtml from "./page.html";
import pageCss from "./page.css";
import pageJs from "./page.js.txt";

const SECURITY = {
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
  "x-frame-options": "DENY",
  "cache-control": "no-store",
  "content-security-policy":
    "default-src 'none'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; " +
    "font-src https://fonts.gstatic.com; connect-src 'self'; img-src 'self' data:; " +
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
};

const assets = {
  "/": { body: pageHtml, headers: { ...SECURITY, "content-type": "text/html; charset=utf-8" } },
  "/page.css": { body: pageCss, headers: { ...SECURITY, "content-type": "text/css; charset=utf-8" } },
  "/page.js": { body: pageJs, headers: { ...SECURITY, "content-type": "text/javascript; charset=utf-8" } },
};

const handle = createHandler(assets);

export default {
  fetch(request, env) {
    return handle(request, env);
  },
};

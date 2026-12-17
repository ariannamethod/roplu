import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { build } from "esbuild";
import React from "react";
import { renderToStaticMarkup as html } from "react-dom/server";
import { ActionButton, Segmented } from "./vendor/@odd/views/controls.mjs";
import { SelectField } from "./vendor/@odd/views/index.mjs";
import { SydIcon } from "./vendor/@syd/react-icons/dist/index.js";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
function output(name, contents) {
  const path = "../src/roplu/static/" + name;
  if (process.argv.includes("--check")) {
    if (read(path) !== contents) throw Error("Run npm run build to update " + name);
  } else writeFileSync(new URL(path, import.meta.url), contents);
}

const h = React.createElement;
function icon(name, size = 18, className = "syd-icon") {
  const glyph = h(SydIcon, { name, size, className });
  if (!html(glyph)) throw Error("Unknown SDK icon " + name);
  return glyph;
}
const button = (id, label, glyph, props = {}) => html(h(ActionButton,
  { id, icon: glyph && (typeof glyph === "string" ? icon(glyph) : glyph), ...props }, label));
const nav = [
  ["overview", "Overview", "desktop"], ["fleet", "Fleet", "globe"],
  ["workers", "Workers", "broadcast"], ["attempts", "Attempts", "play-fill"],
  ["audit", "Audit", "file-text"], ["recovery", "Recovery", "arrow-counter-clockwise"],
  ["settings", "Settings", "sliders-horizontal"],
].map(([id, label, glyph]) => button(undefined, label, icon(glyph, 20), {
  variant: "quiet", "data-view": id, "aria-controls": id,
  "aria-current": id === "overview" ? "page" : undefined,
})).join("\n");

function segments(name, label, choices) {
  return html(h(Segmented, { name, label, defaultValue: choices[0][0],
    options: choices.map(([value, title, glyph]) => ({
      value, label: title, icon: name === "palette"
        ? h("i", { className: "swatch swatch-" + value })
        : glyph && icon(glyph, 16)
    })) }));
}
const interval = html(h(SelectField, {
  id: "interval", value: "10", label: "Refresh interval", className: "interval",
  options: [5, 10, 30, 60].map(n => ({ value: String(n), label: n + " seconds" }))
}));
const endpoints = [
  ["Prometheus metrics", "/metrics", "broadcast"],
  ["Event history", "/api/v1/events", "book-open"],
  ["Controller status", "/api/v1/status", "check-circle"],
  ["OpenAPI schema", "/openapi.json", "file-text"],
].map(([title, href, glyph]) => html(h("li", null,
  h("a", { href }, icon(glyph, 19), h("span", null, title, h("code", null, href)), icon("arrow-up-right", 15)),
  h(ActionButton, { "aria-label": "Copy " + title + " URL", "data-tip": "Copy local URL", icon: icon("copy") }),
  h("small", { role: "status" })
))).join("\n");

const pieces = {
  nav,
  engraving: read("branch.svg").trim(),
  pause: button("pause", "Pause updates", h(React.Fragment, null,
    icon("pause-fill", 16, "pause"), icon("play-fill", 16, "resume")), {
      "data-tip": "Stop automatic refresh in this tab"
    }),
  refresh: button("refresh", "Refresh", "arrow-counter-clockwise",
    { variant: "primary", "data-tip": "Read a new snapshot from the local controller" }),
  theme: segments("theme", "Appearance", [["light", "Light", "sun"], ["dark", "Dark", "moon"], ["system", "System", "desktop"]]),
  palette: segments("palette", "Palette", [["slate", "Slate"], ["sand", "Sand"], ["mono", "Mono"]]),
  density: segments("density", "Table density", [["comfortable", "Comfortable"], ["compact", "Compact"]]),
  reset: button("preferences-reset", "Reset defaults", icon("arrow-counter-clockwise", 16), { variant: "quiet" }),
  interval, endpoints,
  imageCopy: button("copy-image", "Copy", icon("copy", 16), { "data-tip": "Copy the complete image reference", disabled: true }),
  console: html(icon("desktop")), settings: html(icon("sliders-horizontal", 21)),
  controller: html(icon("broadcast", 21)), links: html(icon("link-simple", 21)),
  info: html(icon("info", 17)),
};
const page = read("template.html").replace(/<!--odd:(\w+)-->/g, (_, key) => {
  if (!Object.hasOwn(pieces, key)) throw Error("Unknown component " + key);
  return pieces[key];
});
output("index.html", page);
const tokens = read("vendor/@syd/tokens/syd-tokens.css").split("\n")
  .filter(line => /^  --syd-(space-|radius-|font-(sans|mono|serif):)/.test(line));
if (tokens.length < 10) throw Error("Missing studio tokens");
const design = JSON.parse(read("design.lock.json"));
const workspace = read("vendor/syd-workspace.css");
if (createHash("sha256").update(workspace).digest("hex") !== design.sha256)
  throw Error("Unexpected workspace CSS. Check design.lock.json.");
const colorSource = read("vendor/syd-workspace.json");
if (createHash("sha256").update(colorSource).digest("hex") !== design.jsonSha256)
  throw Error("Unexpected palette values. Check design.lock.json.");
const swatches = Object.entries(JSON.parse(colorSource)).map(([name, colors]) =>
  `.swatch-${name} { --sample-light: ${colors.light.primary}; --sample-dark: ${colors.dark.primary}; }`
).join("\n") + "\n";
output("odd.css", ":root {\n" + tokens.join("\n") + "\n}\n" + workspace + swatches + read("vendor/@odd/views/controls.css"));
const bundle = await build({ entryPoints: ["runtime.mjs"], write: false, bundle: true, minify: true,
  format: "esm", target: "es2022", legalComments: "inline", metafile: true });
if (Object.keys(bundle.metafile.inputs).some(name => name.includes("/react"))) throw Error("Unexpected React runtime");
output("odd.js", bundle.outputFiles[0].text);
const notices = [];
for (const name of ["@odd/views", "@syd/tokens", "@syd/react-icons",
                    "@floating-ui/dom", "@floating-ui/core", "@floating-ui/utils"]) {
  const dir = (name.startsWith("@floating-ui/") ? "node_modules/" : "vendor/") + name + "/";
  const version = JSON.parse(read(dir + "package.json")).version;
  notices.push(name + "@" + version, read(dir + "LICENSE").trim());
  if (name.startsWith("@syd/")) notices.push(read(dir + "THIRD_PARTY_NOTICES.md").trim());
}
output("odd.NOTICE.txt", ["Roplu console. Bundled, tree-shaken modules and selected CSS variables.",
  "Sip Your Drink workspace palettes. Apache-2.0. ODD table sorting and pagination adapted for Roplu.",
  ...notices].join("\n\n") + "\n");

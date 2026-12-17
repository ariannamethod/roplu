# Build the ODD console UI

The console uses selected ODD SDK files in
`console-ui/vendor/`. `console-ui/build.mjs` generates static assets under
`src/roplu/static/`. Keep the generated files in sync with their inputs. The
Python controller serves them without Node.js, React hydration, a CDN or a
runtime package installation.

## Inputs and generated output

| Input | Version | Role |
| --- | --- | --- |
| `@odd/views` | 0.1.1 | `ActionButton`, `Segmented` and `SelectField` markup, shared control CSS and browser table helpers. |
| `@syd/react-icons` | 0.1.0 | `SydIcon` SVG markup rendered during the build. |
| `@syd/tokens` | 0.1.0 | Selected spacing, radius and font-family variables. |
| `@floating-ui/dom` | 1.8.0 | Browser positioning, with core 1.8.0 and utils 0.2.12. |
| React and React DOM | 19.3.1 | Build-only rendering through `renderToStaticMarkup`. |
| esbuild | 0.28.2 | Build-only bundling and minification of the ESM browser entry. |

The vendored versions are the upstream versions. The MIT-licensed table uses
native stable sorting and array slices in this distribution.

The build replaces `<!--odd:...-->` placeholders in `template.html` with SDK
markup and writes `index.html`. It combines selected studio tokens with
`@odd/views/controls.css` in `odd.css`. It bundles `runtime.mjs` into `odd.js`,
retaining inline legal comments and rejecting any React input in the bundle
metafile. Product state, data collection and controller requests remain in the
Roplu source. The generated `odd.NOTICE.txt` contains the installed package
versions, license texts and studio third-party notices.

`console-ui/branch.svg` is copied unchanged from the site's existing
`assets/art/branch.svg`. Its SHA-256 is
`d984b57ab1ee2aad09bdd9a3ab53d318a6f61bf3a60f9d4a4bc7236525eec6a7`.
The template places it in a decorative `aria-hidden="true"` wrapper. See
[the source credits](../ATTRIBUTION.md) for the supplied Tenniel illustration,
PDF provenance and tracing recipe.

## Reproduce and check

Use Node.js compatible with the pinned packages and a supported esbuild platform.
From the controller checkout.

```sh
cd console-ui
npm ci --ignore-scripts --no-audit --no-fund
npm run build
npm run check
```

`npm ci` installs the lockfile's exact dependency graph. Selected SDK sources come
from `vendor/`; registry dependencies need a populated npm cache or network
access. `--ignore-scripts` suppresses dependency lifecycle scripts. Esbuild must
have its matching platform package installed. No install or remote dependency
fetch is needed when an operator merely serves the built console.

`npm run check` rebuilds in memory and compares all generated output bytes with
the checked-in assets. It does not update files. Run it after `npm run build`
and run the controller's normal Python checks before accepting changes.

## Update the UI inputs

Review changes to each vendored source and its license. Keep the selected files
and notices alongside the generated assets. The table is adapted locally.
Compare the generated assets with `npm run check` and rerun the browser suite.
The ODD Views and Floating UI sources carry MIT licenses. The studio token
and icon packages include Apache-2.0 and the upstream Phosphor notices.

## Browser checks

After installing the console build dependencies, run
`PYTHONPATH=src:tests python3 -B console-ui/accessibility.py` from the
repository root with Playwright and Chrome installed. The pinned axe-core
development dependency checks all seven views on desktop and mobile with
both modes and all three palettes. The browser blocks axe's temporary inline styles under the
controller policy. This automated check complements manual keyboard,
contrast and screen reader checks. The console does not serve axe-core.

## Synthetic gallery and limits

The site's current gallery uses ten console views at 1440 and 390 pixels. The views include
Overview, Fleet, Peers, Peer jobs, Workers, Recovery, Attempts, Attempt record,
Audit and Settings. The screenshot filename for Attempt record is `record`.
They come from `tests/test_console_browser.py`, with temporary SQLite state,
`FakeEngine`, synthetic peer reports and a local inventory sample. The held
shipping-rate example records a successful result separately from unconfirmed
cleanup. All screenshots use synthetic fixtures.

With the Python test environment, Playwright and Chrome already available, run
from the controller checkout.

```sh
capture_dir=$(mktemp -d)
PYTHONPATH=src:tests ROPLU_CONSOLE_BROWSER=chrome ROPLU_CONSOLE_SHOTS="$capture_dir" \
  python3 -B tests/test_console_browser.py -v
```

Use `firefox` or `webkit` in place of `chrome` when that engine is installed.
The test checks 1440-, 390-, 768- and 320-pixel layouts and permits only local
GET requests. Captures are written only at 1440 and 390 pixels. The extra
`unavailable` capture is a test case outside the ten-view gallery. Review the
selected pairs before copying them to the site's `assets/console/current/` and
check the site's declared image dimensions and browser tests after replacement.

These checks establish behavior on synthetic local state and the tested browser
engines. They do not verify a real Docker workload, actual peer availability,
or a live remote platform. Static markup and generated notices do not establish
those operational properties. Selected font-family variables name fonts but do
not distribute their binaries.

## Local behavior

The controller serves the site's Roplu mark at `/favicon.svg`. The image
policy allows only same-origin assets. Script, style and connection sources
remain same-origin. No inline script, evaluation or external resource is required.

Only appearance, palette, row density and polling interval persist under
`roplu.console.v1` in local browser storage. Reset deletes that key. When
storage is unavailable, the controls work for the lifetime of the page.
Filters, search, table sorting and current page stay in memory. Sorting applies
to the loaded records. Audit still requests 100 events at a time, and the
local page-size control paginates within that result.

## Shared palettes

The studio design system
defines three palettes with independent light and dark values. Slate gives
controls an indigo accent, Sand uses warm neutral surfaces and Mono removes
color from status indicators. Status labels remain visible in all three.
System follows operating system changes while the console is open. The local
appearance script applies saved values before the first paint.

To update, copy `v1/tokens/syd-workspace.css` and its JSON companion from a reviewed
design checkout into `console-ui/vendor/`. Update both SHA-256 values
in `console-ui/design.lock.json` and run the console build and browser tests.
The controller requires no connection to the design repository.

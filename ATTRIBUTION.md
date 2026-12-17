# Roplu source credits

The Bernstein and Yople components below are distributed under the [Apache License, Version 2.0](LICENSE).
[NOTICE](NOTICE) preserves the original notices. SHA-256 values below identify
the upstream files before adaptation.

## Bernstein

Commit `c4d47fd85c637ec1714103cd5809a290700dad66`

| Upstream path | Roplu path | Upstream SHA-256 |
| --- | --- | --- |
| `src/bernstein/core/lineage/artifact_uri.py` | `src/roplu/evidence/artifact_uri.py` | `1702425a81786671d5fc6f7299f2a557c776ce4647ec049cd77ee03260bd604c` |
| `tests/unit/lineage/test_artifact_uri.py` | `tests/compat/test_artifact_uri.py` | `b4b42202aa7a6d54ab9c00e3caa25f1b894364d00841ac5aeb78773bb1a51d10` |

Roplu relocates the URI module without changing its bytes. The compatibility
test adds a modification notice and imports `roplu.evidence.artifact_uri` in place of
`bernstein.core.lineage.artifact_uri`. The test cases are unchanged.

Original Bernstein notice (`TRADEMARKS.md` refers to the upstream repository)

```text
Bernstein
Copyright 2026 Alex Chernysh

Licensed under the Apache License, Version 2.0 (see LICENSE).
The Apache-2.0 code grant does not include rights to the project
name — see TRADEMARKS.md.
```

## Yople

Commit `ceae04e66ee1ec12a94dc10f4b7b044db0b84935`

| Upstream path | Roplu path | Upstream SHA-256 |
| --- | --- | --- |
| `tests/test_ci_archive.py` | `tests/test_distribution.py` | `726f6ba71252d0d2ca6459baf09b5c8edb7b054bc72cebd651f02fbce0579b13` |
| `scripts/verify_dist.py` | `tools/verify_dist.py` | `dbcb279df2fc8901966e41796145bd9e440fab58e1ff5a3c0cb095eb21f58e7c` |

Roplu adds an adaptation notice, updates the module description and replaces
the hosted catalog's required filenames with a count of exactly one file for
each suffix `.whl`, `.tar.gz`, `.zip` and `.cdx.json`. It removes the hosted
MCP size limits, OpenAPI route validation and JSON import. Hidden paths are
rejected throughout, including `.well-known` and `.nojekyll`. The directory
and symbolic link checks, manifest matching, SHA-256 calculation and command
line interface are preserved.

The bundled LICENSE reproduces Yople's root license. Its root NOTICE uses
the following project name and copyright line verbatim.

```text
bernstein-addons
Copyright 2026 Alex Chernysh
```

The distribution tests credit four short matching fragments from Yople,
including manifest digest and duplicate or mismatched checksum assertions.
Roplu uses its own fixtures, archive layout and failure cases.

## Scope of the archived notices

The [Bernstein license](licenses/bernstein/LICENSE) preserves the upstream
wording, including its copyright appendix. See the original
[notice](licenses/bernstein/NOTICE) and [name policy](licenses/bernstein/TRADEMARKS.md).
Project names identify sources. No endorsement or trademark grant is implied.

The [Yople license](licenses/yople/LICENSE), [notice](licenses/yople/NOTICE),
[org-kit notice](licenses/yople/NOTICE-org-kit) and [credits](licenses/yople/ATTRIBUTION.md)
are unchanged copies from the revision above. References to catalog content
and exporters in those files describe Yople. Roplu includes neither the catalog
nor the exporter. External operating systems and container images have their
own licensing terms and are outside the controller distribution.

## Project name and artwork

The full source archive includes two Roplu README wordmarks,
`docs/brand/readme-light.svg` and `docs/brand/readme-dark.svg`.
Both are original artwork by Alex Chernysh. The Apache
License 2.0 grant for the software excludes the Roplu name, logos, icons
and brand artwork. Section 6 addresses attribution of origin. Existing
third-party licenses and rights in the original illustrations remain
unchanged. For separate permissions, contact hey@sipyourdrink.ltd.

## Console mark

The bundled console uses the Roplu studio mark by Alex Chernysh, adapted
from the paper-on-forest favicon in the Sip Your Drink design collection
at revision e6917860bb87585e9915b3acf41c240032612945.
Its dimensions and accessible context are set by the console header.
The local favicon also uses the original studio mark.
Software licensing does not grant trademark rights.

## Console UI components

In the full Roplu source archive, `console-ui/` contains the reproducible UI
inputs and `docs/odd-ui.md` describes the selected ODD SDK sources, lockfile
and generated assets.
Roplu adapts ODD Views to use native sorting and array slices for pagination.

| Component | Version | Use in the console |
| --- | --- | --- |
| `@odd/views` | 0.1.1 | Static control markup, control CSS and browser table helpers. |
| `@syd/react-icons` | 0.1.0 | Studio SVG icons rendered into HTML at build time. |
| `@syd/tokens` | 0.1.0 | Selected spacing, radius and font-family variables. |
| `@floating-ui/dom` | 1.8.0 | Browser positioning, with core 1.8.0 and utils 0.2.12. |

`@odd/views` includes its MIT license. The selected
`@syd/react-icons` and `@syd/tokens` inputs include their Apache-2.0
license texts. Floating UI includes its MIT license texts.
The studio packages' `THIRD_PARTY_NOTICES.md` files preserve Phosphor Icons
attribution and typography notices. Font-family variables do not bundle fonts.
The generated `src/roplu/static/odd.NOTICE.txt` retains these installed package
versions, full licenses and studio third-party notices. Retain it alongside the
generated UI assets. These notices preserve their source wording. The table
does not replace them.

React 19.3.1, React DOM 19.3.1 and esbuild 0.28.2 are build-only dependencies.
React renders SDK components to static HTML. Esbuild bundles the browser entry.
The build rejects any React input in that browser bundle. The controller needs
neither Node.js nor a package registry connection to serve the generated UI.

The workspace CSS comes from the Sip Your Drink design system (Apache-2.0).
The build verifies its SHA-256 against `console-ui/design.lock.json`.

## Console engraving

`console-ui/branch.svg` is an unchanged copy of the site's
`assets/art/branch.svg`, SHA-256
`d984b57ab1ee2aad09bdd9a3ab53d318a6f61bf3a60f9d4a4bc7236525eec6a7`.
The supplied source is John Tenniel's illustration for Lewis Carroll's
*Alice's Adventures in Wonderland* (1865), extracted from page 39, object 268
of `alice-in-wonderland.pdf` (SHA-256
`73fc3e86cd5f037c69eddf675f6bec923c5a029db78f7da977f025ea8471beaf`).
The supplied PDF's introductory page identifies the original work as public
domain. The site's plate was traced locally with Potrace 2.1.8 using a 3×
bicubic input, threshold 137, turd size 4 and curve optimization tolerance
0.35, with separate spot colors. The console adds no changes to the SVG.
It embeds the plate as decoration inside an `aria-hidden="true"` wrapper.
Neither the source PDF nor its typography or book text is distributed here.

## Optional recovery exercise downloads

The `guest-agent` profile fetches three external files on temporary VMs.
They are absent from the wheel, kit and source archives. The release component
manifest records their download URLs, SHA-256 digests and sizes as optional
files. Review each upstream distribution's notices before use.

| Input | Source and upstream terms |
| --- | --- |
| Qwen2.5-0.5B-Instruct Q4_K_M | [Qwen model card](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/9217f5db79a29953eb74d5343926648285ec7e67), Apache-2.0 |
| llama.cpp b8130 | [Release](https://github.com/ggml-org/llama.cpp/releases/tag/b8130), [project MIT license](https://github.com/ggml-org/llama.cpp/blob/b8130/LICENSE). Review the archive for additional component terms. |
| libgomp1 14.2.0-19 AMD64 | [Debian package](https://packages.debian.org/trixie/libgomp1), [GCC runtime library exception](https://www.gnu.org/licenses/gcc-exception-3.1.en.html). See the package copyright file for individual components. |

Guest operating systems and provider images are external inputs.
The archive includes neither VM images nor provider clients.

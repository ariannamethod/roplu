# Yople sources and credits

This distribution includes a portable snapshot of [Bernstein org-kit](https://github.com/sipyourdrink-ltd/bernstein-addons/tree/fc6ee35c6ff13cdbe4cb04c0eba61726c4a34eda/plugins/org-kit) and uses the [portable exporter](https://github.com/sipyourdrink-ltd/bernstein-addons/tree/fdab1a6d2b76d5cb20d9e17757168a7a4d16fade/plugins/org-kit). The source revision identifies the data. The exporter revision identifies the conversion code.

Yople reorganizes the material for reading and search. It adds a browser interface, summary projections, local and hosted MCP adapters, an OpenAPI document and examples. The public endpoint at `https://yople.org/mcp` runs separately from the downloadable catalog. A downloaded summary is a selection of fields. To compare the full record with the original snapshot, use the workflow JSON and its corresponding entry in the catalog index.

The ten [pilot cases](https://github.com/sipyourdrink-ltd/yople/blob/main/docs/pilot.md) and the company and enterprise definitions are original Yople material. They extend a staged copy of the upstream directory and index. Upstream workflow bytes stay unchanged. For pilots, plan_hash is SHA-256 over the brief, stages and completion_nodes object encoded as compact UTF-8 JSON with sorted keys. Third-party references document related work and do not indicate endorsement.

This collection cites the [O*NET® 31.0 Database](https://www.onetcenter.org/database.html) from the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). O*NET® is a trademark of USDOL/ETA. Yople selected and grouped occupational references, then wrote the fictional cases, thresholds, procedures and checks independently. USDOL/ETA has not approved, endorsed or tested these changes. The [source register](https://github.com/sipyourdrink-ltd/yople/blob/main/teamwork/references.json) identifies task IDs, activity codes, source versions and supplementary credits. No source instructions or raw task lists are distributed here.

The [practice](https://github.com/sipyourdrink-ltd/yople/blob/main/docs/practice.md) and [fieldwork](https://github.com/sipyourdrink-ltd/yople/blob/main/docs/fieldwork.md) collections are original Yople exercises under Apache-2.0. The fieldwork source notes identify the publishers, version evidence and scope of each reference. External manuals, assets and templates are excluded. The fictional settings, checks and expected outcomes come from Yople.

The [Atlas collection](https://github.com/sipyourdrink-ltd/yople/blob/main/docs/atlas.md) adds 150 original Yople exercises with fictional inputs, comparison cases and answer keys. Its [source register](https://github.com/sipyourdrink-ltd/yople/blob/main/atlas/sources.json) records the project references and revisions used for topic context. These references do not imply endorsement.

The [community package](https://github.com/sipyourdrink-ltd/yople/blob/main/docs/community.md)
contains original lending exercises in English, Russian and Simplified Chinese,
plus an adaptation of Amazon's MIT-0 employee-onboarding SOP. The adaptation
keeps only a fictional alias-state review, omitting requests for personal details,
alias registration, email and hardware selection. [Its source register](https://github.com/sipyourdrink-ltd/yople/blob/main/community/sources.json)
pins the original file, digest, authors, licenses and changes. Evergreen's booking
documentation is contextual reading under CC BY-SA 3.0; its prose, data, images
and translations are not redistributed. Neither source endorses Yople.
The offline library also includes this register at `community/sources.json`.

Keep the following files with distributions.

- [LICENSE](LICENSE) contains the full Apache License, Version 2.0.
- [NOTICE](NOTICE) credits bernstein-addons, Copyright 2026 Alex Chernysh.
- [NOTICE-org-kit](NOTICE-org-kit) credits bernstein-org-kit, Copyright 2026 Alex Chernysh.

Section 4 of the license covers redistribution and notices of changes to files. Section 6 covers trademarks. Independently installed software and linked works keep their own licensing terms.

The English site notes were written for Yople. The [studio metadata repository](https://github.com/sipyourdrink-ltd/legal) identifies the studio and its general contact. This distribution does not include the studio’s shared policy documents, shared footer data or custom 404 artwork.

## Community decision references

The community exercises also use the following topics as context. Their wording,
fictional inputs, calculations and comparison cases are original Yople material
under Apache-2.0. No upstream agent, account, deployment, file operation or
schedule is executed. The [source register](https://github.com/sipyourdrink-ltd/yople/blob/main/community/sources.json)
pins each exact file, author, digest, content license, exclusions and changes.
The original authors do not endorse these exercises. Raw source eligibility and
admission of an independently written Yople record are separate decisions.

### OpenClaw topic references

[Othmane BLIAL's examples](https://github.com/OthmaneBlial/awesome-openclaw-examples/tree/a68f2250a99303676e8e2e6dbd1bf7aa825d5270)
provide the topics of feature demand, support planning, volunteer coordination,
packing and household scheduling. Yople adds exact-ID reconciliation, cumulative
deadline checks, locked duties with reset gaps, per-item reusable peaks and
explicit recurrence anchors. No prompt passage, guide, personal input or source
translation is included. The last three raw prompts remain excluded from import;
only independently written fictional ideas are used. The complete MIT notice is
retained for clarity and with any permitted reused portions:

```text
MIT License

Copyright (c) 2026 Othmane BLIAL

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Snapshot replacement reference

[Valtteri Melkko's Maintainer Runbook](https://github.com/valtterimelkko/Benchmarks/blob/6dc2e75355b6577e7611f2fa6f7b3cfbf0ae4418/docs/MAINTAINER-RUNBOOK.md)
provides the snapshot safeguard topic under MIT. The Yople exercise adds a
candidate-bound receipt set, duplicate handling and a mandatory feed roster
alongside a supplied minimum. No provider data, code or deployment instructions
are reproduced. Retained notice:

```text
MIT License

Copyright (c) 2026 Valtteri Melkko

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Copy and revision references

[ZuyVladislav's copy-only pattern](https://github.com/ZuyVladislav/ai-workspace-blueprint/blob/ae82af81dfcca92b1ef9afca0c0ce41461465def/patterns/copy-only-backup.md)
is under [Apache-2.0](https://github.com/ZuyVladislav/ai-workspace-blueprint/blob/ae82af81dfcca92b1ef9afca0c0ce41461465def/LICENSE).
No separate NOTICE was identified at that revision. Yople adds copy-bound
fictional receipts, explicit inventory exhaustion and a supplied review date.
It reproduces no command, path, configuration or retention policy and grants
no permission to delete anything.

[Lune's local revision request](https://github.com/Ironspacesy/Lune-AI-Library/blob/70a119e3ef273d8f91aaea74718f21bdb9dc0629/workflows/ai-filmmaking/revision-template.md)
is under [CC BY 4.0 where Lune holds rights](https://github.com/Ironspacesy/Lune-AI-Library/blob/70a119e3ef273d8f91aaea74718f21bdb9dc0629/LICENSE).
The original fictional Yople exercise introduces frame coordinates and tests
the complete movement of every affected clip against supplied protected ranges.
No form fields, prompts, wording, translation, media or third-party works are
reproduced. This topic reference does not extend permission to linked assets.

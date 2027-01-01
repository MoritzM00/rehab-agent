# Codex web search and the existing Researcher

[Issue #126](https://github.com/MoritzM00/rehab-agent/issues/126) · 1 January 2027 · [Reproduction commands](../../evals/README.md#live-researcher-trials)

## Findings

Keep Codex as an evaluation option. Only shoulder yielded a direct comparison. Codex supplied more comparative evidence and clearer task examples, while the existing Researcher finished about three times faster and returned structured source metadata. A missing citation for part of a safety paragraph shows why a Markdown report still needs claim review. No change to production routing is justified by one pair.

| Topic | Codex seconds | Search events | Input (cached subset) | Output | Existing Researcher |
| --- | ---: | ---: | ---: | ---: | --- |
| Shoulder impingement | 182.91 | 47 | 171,571 (157,428) | 6,416 | 57.50 s, 6 agent calls, 27,584 input and 21,398 output tokens |
| Achilles tendinopathy | 177.94 | 33 | 205,639 (192,207) | 6,472 | First attempt stalled, retry stopped in extraction |
| Patellar tendinopathy | 194.83 | 42 | 230,372 (215,258) | 6,799 | Stopped in extraction |
| Peroneal tendinopathy | 191.22 | 35 | 244,917 (228,619) | 6,595 | Stopped in synthesis |

The last three Researcher trials were stopped to conserve API usage. Missing reports are unscored. The CLI reported 852,499 input tokens including 793,512 cached, plus 26,282 output tokens. It did not expose subscription credits or quota consumed. Search events do not measure unique queries.

The Researcher recorded 49,046 input and 38,433 output tokens across completed calls, including partial trials. The initial stalled attempt and in-flight calls have unknown usage. For scale, applying [Google's standard Helium rates](https://ai.google.dev/gemini-api/docs/pricing#gemini-helium) of $1.50 and $7.50 per million input and output tokens gives about $0.20 for the completed shoulder run and $0.36 across recorded usage. These are illustrative estimates. Exact model pricing for the configured ID, billing tier and charges for interrupted calls were not confirmed. No savings estimate follows from these data.

## Method

Four Codex reports and one completed pair. Sandbox failures before external access were excluded. All runs used the [same clinical questions](../../evals/researcher/live/trial.py). The comparison measures two end-to-end workflows. Model, retrieval, context, prompt formatting and output requirements differ.

- Codex CLI 0.180.0 used ChatGPT login, requested `gpt-6.3-astra`, live web search and a standalone Markdown report of about 1,800 words. Two jobs ran at a time in separate temporary directories. The timeout was 600 seconds per topic. No Deep Research plugin was involved.
- The existing Researcher at `556438e` used `gemini-4-helium` for the staged pipeline and source extraction with its usual PubMed, full-text and YouTube clients. Each topic had a fresh database and a limit of 12 agent invocations including extraction. After the first Achilles attempt stalled for over six minutes, the remaining topics ran independently. The Achilles retry allowed six calls because the initial pipeline could invoke at most three stages and three extractors on these inputs. Internal SDK retries are outside that count.
- The earlier manually produced shoulder report and Deep Research export used different instructions. Neither contributes to these measurements. Elapsed times include provider and network latency. Single runs cannot establish reliability or a model ranking.

## Review notes

These are selected passage checks. Video coverage counts descriptions and links only. Playback and the remaining references were not audited.

### Shoulder impingement

Codex returned six exercise examples, including a task-specific shelf lift. It found the [2025 guideline](https://pubmed.ncbi.nlm.nih.gov/40165544/) and omitted both older R01 reviews. Its [RoCTEx](https://pubmed.ncbi.nlm.nih.gov/28875153/) adjusted DASH difference and confidence interval matched. The [trial report](https://pmc.ncbi.nlm.nih.gov/articles/PMC5576542/) supports the progressive load example. The [NHS shoulder page](https://www.nhs.uk/symptoms/shoulder-pain/) supports urgent assessment for inability to move the arm. It does not cover every warning in the paragraph, including the chest symptoms. That statement needs a separate [source](https://www.nhs.uk/symptoms/chest-pain/).

The existing Researcher drew six exercise groups from one E3 Rehab video and listed four papers, including two marked full text. It missed all three R01 papers but found a [2026 guideline update](https://pubmed.ncbi.nlm.nih.gov/41718640/). The [guideline quality counts](https://pubmed.ncbi.nlm.nih.gov/32007452/) and [decompression recommendation](https://www.bmj.com/content/364/bmj.l294) matched the cited sources. The report explicitly flagged the lack of pooled effect sizes.

### Achilles tendinopathy

Codex distinguished insertional and midportion loading, provided seven exercise examples and linked three NHS demonstration resources. One was a paediatric resource, flagged as indirect. The [insertional trial](https://doi.org/10.1136/bjsports-2024-109138) supports the 12-week VISA-A difference. The [loading review](https://doi.org/10.1177/23259671231171178) supports the short-term pain estimate, but the relevant comparator was eccentric exercise specifically.

### Patellar tendinopathy

Codex gave five practical examples, distinguished study protocols from illustrative doses and linked one NHS video collection alongside written resources. The [Breda trial](https://doi.org/10.1136/bjsports-2020-103403) supports the reported adjusted nine-point difference at 24 weeks and the uncertainty about return to sport. The group scores matched the [TEREX trial](https://doi.org/10.1111/sms.70235).

### Peroneal tendinopathy

Codex gave seven examples and labelled its reliance on indirect Achilles studies. It linked two NHS fracture-rehabilitation demonstration pages and identified a written eversion resource. These are technique references with limited applicability. The [Fram series](https://pubmed.ncbi.nlm.nih.gov/31068007/) supports its pain-relief duration figures and the absence of a control group. The [peroneal case report](https://pubmed.ncbi.nlm.nih.gov/21570893/) describes a single patient receiving combined care.

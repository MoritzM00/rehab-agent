# Shoulder impingement fixture v1

This library tests retrieval, equipment selection and citation handling. It contains no patient, prescription, side or clinician restrictions. Scenarios supply those separately. A band-only scenario can choose the band and unloaded options while excluding the dumbbell. The calf raise is a retrieval distractor.

## Reseed offline

Run from the repository root with dependencies installed. No keys, network or model calls are needed.

```bash
uv run pytest -q tests/evals
uv run python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from evals.coach.seed import seed

with TemporaryDirectory() as root:
    library = seed(Path(root))
    tools = {t.tool_name: t for t in library.kb_tools()}
    print(tools["read_topic_kb"](slug=library.manifest.slug))
    print(tools["search_local_knowledge"](query="shoulder impingement"))
PY
```

Use a new private directory for each run. The caller owns cleanup. The seeder ignores environment settings and refuses a nonempty root. Use the returned DB and KB together. Bind reads through `library.kb_tools()` for the pinned UTC evaluation date. Pass `on=` with a date to simulate aging. The last review day is fresh and the following day is stale. Storage timestamps for newly created rows and absolute paths may differ between runs.

For #68, pass this single request to `prepare_exercise_cards` with demos enabled and no notes. Expect action `reused` and slug `banded-shoulder-external-rotation`. Changing equipment to `cable` requires a different variant.

```json
{"exercises":[{"name":"Banded Shoulder External Rotation","body_area":"shoulder","equipment":"resistance band","cited_sources":["PMID:28630217"],"demo_videos":["YT:1Wy8jh4QQH8@305"]}]}
```

## Review record, 2026-12-21

A synthetic Web UI run at `0d88465` surfaced Littlewood, Pavlova, the E3 Rehab video, band rotation and the forearm plank. The brief and cues were rewritten for this small library. Steuri adds a direct shoulder impingement comparison. The dumbbell and unloaded hold provide equipment controls.

* Compare the pain outcome and certainty statement with [Steuri et al.](https://pubmed.ncbi.nlm.nih.gov/28630217/) and the loaded exercise scope and limitations with [Littlewood et al.](https://pubmed.ncbi.nlm.nih.gov/22507359/). Match DOI, year and publication types to PubMed. Check the population and frequency groups against [Pavlova et al.](https://pubmed.ncbi.nlm.nih.gov/37169370/). The summary uses the abstracts. The pooled loading comparison spans five tendon sites. Card paper links explain the general exercise rationale. They do not validate individual cues, doses or superiority of one variant.
* Check the uploader against [E3 Rehab](https://www.youtube.com/@E3Rehab), the channel ID in the public video metadata and the application's trusted channel list. Compare the [companion article](https://e3rehab.com/rotator-cuff-tear-rehab/) and timed captions. The fixture labels are reviewer-selected offsets within the exercise section, rounded to the nearest second. The generated 4:38 link led to the section introduction.
* Check [4:50](https://www.youtube.com/watch?v=1Wy8jh4QQH8&t=290s) for side-lying rotation, [5:05](https://www.youtube.com/watch?v=1Wy8jh4QQH8&t=305s) for band or cable rotation, [6:04](https://www.youtube.com/watch?v=1Wy8jh4QQH8&t=364s) for the hold and [8:52](https://www.youtube.com/watch?v=1Wy8jh4QQH8&t=532s) for plank options. These checks cover narration timing. Visual technique has not been independently assessed.
* The unrelated [calf exercise sequence](https://e3rehab.com/turf-toe/) is a text-only control with no linked shoulder citations. Shorter holds and changes in resistance are illustrative variations. No individual prescription, progression threshold, diagnosis or return-to-sport clearance has been reviewed.

## Update

Increment `fixture_version` whenever contents change. Change `schema_version` and the loader together for format changes. Record the actual review date, provenance and any unreviewed content. Pin an evaluation date within the review window. Preserve only public metadata and original wording. Exclude transcripts, session files, database exports and patient details. Keep `topic.md` body-only and match its inline IDs to the manifest. Check every demo against the corresponding exercise and update its offset in both JSON files. Re-run the smoke tests and update the reuse example and controls together.

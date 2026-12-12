# Independent classic 2D acceptance

[m1.mjs](m1.mjs) through [m6.mjs](m6.mjs), and [lib.mjs](lib.mjs), are unchanged copies of the 80 classic tests and shared harness from `loopeng4aiagents` revision `cd4baee43c8ce6149dad16d0c0aab8b2bd151f60`, under Apache-2.0. No reference game implementation is included. The operator-owned [runner](run.mjs) runs those tests in Chromium, then the four additional checks in [visual.mjs](visual.mjs).

By default the matrix contains all 84 unique IDs: M1 12, M2 12, M3 17, M4 11, M5 12, M6 20. An explicit `--milestones` selects an ordered cumulative prefix, such as `M1` or `M1,M2`. The cumulative totals are 12, 24, 41, 52, 64 and 84. Gaps, reordered or repeated milestones, unknown IDs and empty selections are rejected. Every selected check runs unchanged; future milestones are neither run nor reported as failures or skips.

The report's `milestones`, `automatic_acceptance_scope` and `matrix_sha256` identify exactly the selected matrix; `full_matrix_sha256` identifies the complete suite. Passing M1 means only the twelve M1 checks passed. It does not claim completion of M2–M6. An absent entry page or browser/setup failure returns explicit failures for every selected check. It is never a skip or pass. Configure each staged project to use the same cumulative prefix for its baseline, attempts and final verification.

```sh
node acceptance/run.mjs --game /path/to/candidate --out /path/to/report.json --evidence /path/to/persistent/browser
node acceptance/run.mjs --game /path/to/candidate --out /path/to/report.json --evidence /path/to/persistent/browser --milestones M1
node --test acceptance/selftest.mjs
node acceptance/run.mjs --list
node acceptance/run.mjs --list --milestones M1,M2
node acceptance/negative-controls.mjs --game /path/to/independent-reference --out /path/to/negative-controls.json
```

The runner requires Node and the Playwright Node API. `NODE_PATH` may point at the controlled installation. `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` selects the preinstalled Chromium binary. Chromium's sandbox remains enabled; software 2D rendering avoids first-paint GPU context loss. Fresh browser contexts block external networking and service workers. No native model or agent-authentication key is used.

The four extra criteria verify visible colors in desktop/phone canvas pixels, movement and collectible removal in rendered pixels, and real-time keyboard/touch play without writing simulation hooks. Palette matching allows 24 RGB units for rasterization; expected colors must occupy multiple opaque pixels. These checks do not certify every shape or aesthetic detail.

Screenshots and their SHA-256 hashes are retained with viewport and pixel measurements in the evidence directory. Its `report.json` records `human_visual_review.status: pending` independently of `automatic_acceptance`. A human still needs to inspect appearance, readability and gameplay. Neither image generation nor image input to the text-only coding model is involved.

Before acceptance, the runner also attempts desktop and touch-phone screenshots without waiting for simulation hooks. These diagnostic images can show an incomplete game even when `SparkRun` is missing. Each navigation and screenshot has a three-second timeout. Capture errors are recorded without changing acceptance results. `diagnostic_screenshots` is separate from the visual criteria's `screenshots`, and every diagnostic image is marked `acceptance_evidence: false`. If the entry page or browser is unavailable, the report records why diagnostic capture was unavailable.

The negative-control fixture is separate from acceptance. It injects browser-memory faults into an independently supplied positive reference: blank canvas, frozen drawing with moving simulation, blocked keyboard direction, blocked touch direction and a console error. Each must fail the intended check. It never supplies source code to the coding workspace or changes acceptance assertions.

Use the controller's persistent `{artifacts}/browser` placeholder for `--evidence`; `{report}` and the disposable `{workspace}` are temporary and are removed after verification. Acceptance files and the specification must be frozen before the model run. Do not change assertions in response to a candidate failure.

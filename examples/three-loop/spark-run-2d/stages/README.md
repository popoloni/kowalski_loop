# Sequential Spark Run contracts

Each directory contains a physical cumulative specification and a provenance manifest. Select **M1 first**. Advance to the next stage only after the independent verifier accepts the current product and the operator selects the next stage. These files do not start or automatically advance a run.

| Stage | Scope added | Cumulative criteria |
|---|---|---:|
| M1 | Foundation: interface, state, map, clocks, title/start, DOM, HUD and actual initial canvas scene | 12 |
| M2 | Spark movement and collection | 24 |
| M3 | Drones and collisions | 41 |
| M4 | Overload | 52 |
| M5 | Progression | 64 |
| M6 | Presentation, controls, audio, accessibility and browser/pixel checks | 84 |

The [generator](generate.mjs) copies normative fragments and acceptance criteria verbatim from the [canonical specification](../spec/SPEC.md). Stage-boundary prose explicitly defers future gameplay effects while retaining the complete public state shape and callable method signatures. M1 contains no future milestone criteria, drone AI, collection, collision or overload implementation rules. Its real state, DOM and clocks must work, and its canvas must render the initial maze, collectibles and actors using the canonical visual identity. A blank canvas is not a completed foundation. The unchanged 12 M1 checks do not independently prove the rendered pixels; capture browser evidence and review it separately. Matching tests through fabricated output is prohibited. Later stages add requirements cumulatively and preserve the accepted product.

To materialize and validate the fixtures from the repository root:

```sh
node examples/three-loop/spark-run-2d/stages/generate.mjs
node examples/three-loop/spark-run-2d/stages/generate.mjs --check
node --test examples/three-loop/spark-run-2d/stages/generate.test.mjs
```

Each `stage.json` identifies its specification, companion map, source hashes, copied fragment locations, criterion IDs and exact fixed verifier arguments. Use `--milestones M1` for M1, `--milestones M1,M2` for M2, and so on; do not substitute a dynamic milestone placeholder. Baseline, attempts and final verification for a stage must use the same matrix. No test criterion is rewritten or weakened.

The next run must start from an immutable copy of the previous stage's independently accepted product. Keep controller logs, test sources and manifests outside the agent workspace; expose only the selected physical specification, its map and the accepted product files. Never seed from an unverified attempt. No game implementation or seed code is supplied here.

Upstream attribution remains [Apache-2.0](../../../../llmstack/three_loop/reference/LICENSE), [loopeng4aiagents](https://github.com/popoloni/loopeng4aiagents), commit `cd4baee43c8ce6149dad16d0c0aab8b2bd151f60`; each manifest carries that provenance. Browser and pixel checks provide machine evidence. Human visual and playability review remains separate.

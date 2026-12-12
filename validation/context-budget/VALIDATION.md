# Context recovery validation — 2.3

153 model-free controller tests completed and passed: 56 token/context tests (including 17 new context-recovery cases), and 97 core/controller/selected historical regressions.

The new cases cover exact 4K overflow and 8K acceptance, the 6016/6017-token boundary, configuration preview versus application, byte-preserving backup, approved-loader preservation, active-session locking, supported limits, common-config compaction overrides, true truncation retention, and actual local HTTP/SSE error responses with synthetic data. Byte-size rejection remains HTTP 413. Model weights, real Claude and macOS were not run.

An attempted larger combined regression group and an audit group timed out. Their incomplete transcripts are retained as regression-tests.txt and audit-tests.txt and are not counted as passed runs. This delivery does not claim a new completion of the entire historical/audit suite.

The small overlay uses the previous hash-checked updater with a new revision and payload. The updater's eight regression tests are recorded separately. Checks do not establish a successful game implementation or an 8K memory guarantee.

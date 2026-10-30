# T16 exact-candidate CI time budget correction

Original fixed candidate: `0fd69d3321961efd5ba21c6fcc97ae33a4c5ad61`.

The push workflow [41011543548](https://github.com/Gudundun/TradingSystem/actions/runs/41011543548) completed SUCCESS: all 1319 tests passed in 782.54s, DEV health and final pre-commit succeeded. This remains valid evidence only for that SHA.

The PR workflow [41011550476](https://github.com/Gudundun/TradingSystem/actions/runs/41011550476) was cancelled twice. Both check annotations explicitly say `The job has exceeded the maximum execution time of 20m0s`.

| Attempt | Full tests | Remaining checks | Overall conclusion |
|---|---|---|---|
| 1 / job 123918337876 | 1319 passed in 1186.02s | DEV health and final pre-commit skipped | CANCELLED, not PASS |
| 2 / job 123925266610 | 1319 passed in 1174.61s | DEV health succeeded; final pre-commit cancelled | CANCELLED, not PASS |

Raw logs are preserved in this clone's `.git/t16-ci-push.log`, `.git/t16-ci-pr-attempt1.log`, `.git/t16-ci-pr-attempt2.log` and in the linked GitHub workflow attempts. The first attempt was rerun once, then stopped after the same confirmed timeout recurred. No test failure was observed in either completed pytest summary; this does not convert a cancelled job into success.

Minimal correction: increase only the quality job's total timeout from 20 to 30 minutes, allowing measured ~19m35s–19m46s test durations plus provisioning, static checks, health, pre-commit and cleanup to finish within a bounded budget. PostgreSQL install timeout remains 5 minutes; every check, assertion, test and database safeguard remains unchanged. No new service, runner type, dependency, parallel execution or runtime behavior is introduced. Actual usage and cost remain UNKNOWN.

The earlier R02 Standards PASS / Spec PASS_WITH_LIMITS apply to the original candidate. Their original reports are preserved alongside this note. Next review reuses their full original coverage and independently checks the complete delta to the new fixed SHA, including this workflow change. New exact-SHA CI must be obtained after review; the original push success is not transferred to the new SHA. No Merge, cleanup, archive, next-ticket or real-account authorization is implied.

# Changelog

**English** | [简体中文](CHANGELOG.zh-CN.md)

All notable changes to PromptPerp will be documented here. The project follows
Semantic Versioning after the first tagged release.

## [Unreleased]

### Security

- Update aiohttp to 3.14.4, its yarl dependency to 1.25.1, certifi to 2026.10.19
  and build tooling to setuptools 84.1.0. Rebuild development environments
  from both requirements files. The package also declares minimum fixed versions.

### Fixed

- Allow a fresh interpreter to import storage before accounting and load packaged migrations.
- Compare live monetary approvals without float rounding; reject non-finite or
  non-positive money before external effects. Preserve valid legacy numeric callers.
- Guard fractional settlement persistence and idempotent restart replay with synthetic
  tests, and document exact downstream capital continuity in both languages.
- Recognize numeric minimum-notional rejections, validate actual rebalance increases
  against required symbol rules, and cover serialized budget clocks with offline tests.
- **Migration** — pass `rules` by keyword to `plan_basket_rebalance`. Reject mismatched
  instruments, invalid leverage, non-finite amounts and rounding across trade limits.
- Check order identities, fill progress and protection status. Correct short triggers,
  recover proven interrupted closes and block settlement until cleanup is confirmed.
- Bound trade and funding history reads. Reject late confirmation, repeated quarantined
  events and conflicting replays. Close SQLite handles and verify durable posting evidence.
- Harden source and distribution scans. Expand the offline recovery example and
  retain regression coverage for mandatory Testnet acceptance.
- Bounded, identity-checked read-only confirmation of incomplete FILLED acknowledgements.
- Added opt-in exact post-fill convergence with stable refresh scope, durable request
  budget admission and restart-safe settlement holds, with synthetic regression tests.
- Documented integration requirements and non-universal policy decisions in both languages.

### Added

- Generic virtual position ownership, fill recovery and balanced basket execution.
- Shared account locking with distinct contention and reconciliation failures.
- Explicit-baseline equity history, offline curves and scheduled delivery callbacks.
- Bilingual integration and migration guidance for the new library components.

- Initial public alpha candidate with a clean Git history.
- StrategySpec validation, deterministic signal interpretation and offline evaluation.
- Sandboxed candidate execution and single-use operator approvals.
- Recoverable execution, portfolio risk, accounting and deployment control planes.
- One offline-only `threshold_momentum` example strategy.

### Security

- Update `multidict` to 6.9.1, `setuptools` to 83.0.0 and `wheel` to 0.46.2
  for CVE-2026-104874, CVE-2026-59890 and CVE-2026-24049 respectively.
  Require the patched build-tool versions for isolated source builds as well.

- Added restricted API-permission checks and stricter uncertain-order classification.

- Updated `aiohttp`, `idna` and `urllib3` to versions with no known vulnerabilities
  in the audited lock snapshot.
- Pinned GitHub Actions to reviewed immutable release commits.
- The public distribution excludes proprietary strategies and live strategy services.
- Tests block network and SMTP access and scan source and artifacts for secret-like
  material.

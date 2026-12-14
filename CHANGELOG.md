# Changelog

All notable changes are recorded here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions are
tagged releases (see GitHub Releases).

## [Unreleased]

## [0.1.2] — 2026-12-14

Post-publication polish: live-doc and test URLs updated to the renamed
`pipecat-lan` repository (dated evidence records kept as captured), and
the brand-clearance identity note updated for the rename. Verified
offline and in CI: 677 tests passed.

## [0.1.1] — 2026-12-14

Macro-layout cleanup and publication: operator CLIs moved from the
repository root into `tools/` (#118), live docs genericized to
checkout-relative paths, `CODE_OF_CONDUCT.md` added, and the repository
renamed to `pipecat-lan` and made public after a clean full-history
secret scan (#119). Verified offline and in CI: 677 tests passed.

## [0.1.0] — 2026-12-14

First publication-ready baseline. Consolidates the dangling-worktree
cleanup (#63 capacity decision table, #64 catalog-default tests, #65
rollback checklist), the opt-in session-recording handoff and its
teardown hardening (#114), canonical live-path references (#115),
GitHub Actions CI with a coverage floor for transport/auth/recording
modules, and the standard publication surface (LICENSE, SECURITY,
CONTRIBUTING, templates). Verified offline: 677 tests passed.

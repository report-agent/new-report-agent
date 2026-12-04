# Proposal: optional synchronous storage adapters for extensions

## Problem and resulting behavior

Extensions that own auxiliary relational data need consistent connection selection,
session ownership and dialect-specific upserts. Embedding these in each business
module couples persistence to environment variables and application schemas.

`backend/packages/storage-adapters/` provides an independently installable package.
An extension supplies a `DatabaseConfig`, models and an optional initializer; the
package owns provider dispatch and lazy engine/session lifecycle. A backend/URL
mismatch fails explicitly. No fallback database is created after a MySQL error.

The host application now consumes this same package through a locked workspace
dependency. Its configuration bridge, table registration, compatibility DDL,
legacy-data imports and backfills remain application code.

## Proposed upstream scope

Suggested title: **Add optional SQLAlchemy storage adapters for extension-owned data**.

The standalone change is limited to the package directory, its README and its tests.
If maintainers accept it into their workspace, add only the agreed workspace wiring.
The host application's adoption is a separate change and must not be included in a
public framework PR. The package name and home are provisional pending agreement.

This proposal adds no MySQL backend to core authentication, run/thread persistence,
LangGraph checkpointing, scheduling leases or migration infrastructure. Those paths
have different async and concurrency requirements. A PR titled "MySQL support for
DeerFlow" would overstate this change.

## Public API

- `DatabaseConfig(backend, url)` uses explicit configuration and suppresses URL repr.
- `DatabaseProvider` defines URL validation, engine creation and upsert construction.
- `ProviderRegistry` provides isolated registries with duplicate-name checks.
- `Database` provides lazy initialization, caller-owned sessions, transactional
  context managers, provider dispatch and terminal disposal.
- `LONG_TEXT` provides an optional Text/MySQL LONGTEXT variant without defining models.

MySQL/PyMySQL is an optional extra; installing SQLite support does not require it.
No application import, environment-variable convention, table name or production
connection detail is required. The package is a library dependency, not a registered
DeerFlow runtime plugin or a published distribution.

## Validation performed (2026-11-02)

- Built a wheel using `uv build --wheel --package deerflow-storage-adapters`.
- Installed the wheel plus only its declared extras in a fresh virtual environment.
- Ran the package's 19 tests there against an isolated MySQL 8.4.13 Docker container;
  all passed, including the actual connection/commit/rollback/upsert check.
- Verified importing the wheel does not import the host application or harness.
- The test container was removed after verification; existing databases were not used.
- Application regression covers original environment configuration, compatibility
  DDL, explicit SQLite selection, subscriptions, billing/refunds, conversation history,
  layouts and use of the installed generic `Database` implementation.
- Combined offline package/application regression: 44 passed, with the opt-in MySQL
  test skipped there; that test passed separately in the isolated wheel/MySQL run above.

See the [package README](../backend/packages/storage-adapters/README.md) for commands,
upsert semantics and how to opt into MySQL integration tests.

## Review considerations

Follow-up hardening adds validated `EngineOptions` for connection pool and socket
timeouts, per-connection SQLite foreign keys/WAL/FULL durability, and explicit
failure tests for MySQL pool exhaustion, slow reads and dead idle connections.
`DatabaseProvider.engine()` now accepts keyword-only `options`.
Socket timeouts do not prove transaction outcome; writes are not replayed.

Host-only changes reduce conversation lock scope, avoid writes when reading an
existing credit balance and combine category counts. Interrupted template-order
reconciliation is a separate offline host tool: stop every generating worker,
back up the ledger, dry-run and inspect artifacts before applying. Missing or
ambiguous evidence is not automatically refunded. These host changes do not belong
in the proposed generic package PR.

Follow-up verification (2026-11-02): combined offline package/application tests
60 passed, with 4 opt-in MySQL checks skipped; the independently installed wheel
ran all 32 package tests successfully against disposable MySQL 8.4.13, including
those four checks. Ruff and distribution build checks passed. This establishes
tested failure behavior, not production load capacity or a multi-instance guarantee.

The benefit is a testable boundary for extension-owned data, rather than additional
features on top of SQLAlchemy. If upstream has no such requirement, a standalone
extension repository may be a better fit than another core workspace package.

Before opening a public PR, confirm the maintainers want this abstraction and its
synchronous scope, agree the package name/location, and port the standalone change
onto a clean current upstream branch. Include independent test evidence and the
minimal integration example. The existing private application branch is not a
suitable PR head for the public upstream repository.

Outstanding beyond this proposal: async adapters, core MySQL persistence/checkpointer
support, non-PyMySQL drivers, multi-instance initialization locks and a server-version
matrix. None are claimed by this implementation.

## Submitted upstream (2026-11-02)

- Scope proposal: https://github.com/bytedance/deer-flow/issues/7801
- Draft PR: https://github.com/bytedance/deer-flow/pull/7802
- Public submission contains the independent example under
  `examples/deerflow-storage-adapters/` plus a discovery link in the upstream README.
  It does not change default backend dependencies or upload business/deployment code.
- Created from a clean upstream checkout with a single public commit, not by publishing
  private repository history. Public content and commit identity were audited separately.
- AI assistance is disclosed. The human-review confirmation remains unchecked until
  the author reads and accepts responsibility for the change.
- No Actions workflow changes are included in this initial draft; standalone tests
  and build/lint evidence are recorded in the PR body. Maintainer feedback may change
  the preferred package location or whether it belongs in the upstream repository.

## Review follow-up (2026-11-03)

Reviewer `willem-bd` identified three documentation-consistency gaps. Commit
`4b44831a5d6c3754ab54375a04bf15476402f891` registers the example in both root AGENTS.md
indexes, documents engine-wide READ COMMITTED transaction semantics, and explains the
non-reentrant initializer contract in the class docstring, README and scoped guide.
The host library documentation mirrors the same isolation/initialization notes.

Independent wheel build and Ruff checks passed; existing offline tests: 28 passed,
4 opt-in MySQL tests skipped. Executable code is unchanged. Replies were posted to
the three review comments; approval and discussion resolution remain with reviewers.

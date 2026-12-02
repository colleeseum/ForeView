# Architecture

This document describes the architecture currently implemented in the repository. It is not a
target-state design.

The accepted repository organization plan is recorded separately in
[`structure/arch-01a-plan.md`](structure/arch-01a-plan.md). Its scope is agreed, but implementation
PRs still require review and maintainer merge approval. Shared browser modules live under
`static/shared/`, and all browser feature implementations use capability directories.
`static/shared/icon-actions.mjs` and `templates/_icon_actions.html` share the contextual
action contract and `static/shared/ui.css` tokens. Delegated tooltip behavior supports
refreshed rows without binding business actions; workspace adoption is explicit.
All application service implementations use capability packages. Synthetic development tools
live under `devtools/synthetic/`, outside the production dependency graph.

## System shape

ForeView is a local-first personal and household financial management, analysis, and modelling
system backed by one SQLite database per runtime. Its implemented financial domains are currently
oriented toward Canadian personal finance, tax, and retirement planning. Server-rendered pages
establish the workspace, and vanilla JavaScript ES modules call JSON APIs for interactive behavior.
The application is assembled by `create_app(RuntimeConfig)` in `app.py`.

```text
Browser templates and ES modules
              |
         Flask blueprints
              |
   application services and read models
              |
       repository interfaces
              |
       per-runtime SQLite database

External documents and APIs
              |
 provider registries and ingestion adapters
              |
 services, repositories, and normalized domain records
```

The application is currently a single process and a single-user local workspace. It has CSRF
protection for state-changing browser requests but no user authentication or tenant isolation.

## Composition and runtime boundary

`app.py` is the composition root. It creates the Flask application, registers core and
institution-owned blueprints, installs CSRF verification, and exposes runtime dependencies through
`app.extensions`. Request handlers obtain the current database connection and other runtime
services through `web.dependencies.dependency`.

`infrastructure.runtime_config.RuntimeConfig` owns a runtime directory, immutable configuration,
SQLite connection creation, and optional TLS paths. The normal profiles are:

- `.runtime/dev` for disposable synthetic development data;
- `~/.local/share/retirement-finance/prod` for private data.

Runtime databases, configuration, credentials, and imported financial documents are deliberately
outside source control. The application binds to localhost by default.

## Main layers

### Domain

`domain/` contains mostly frozen dataclasses representing financial facts and projection values.
It has no persistence or HTTP responsibility. Monetary conversion helpers centralize cents and
`Decimal` handling. Public-rule packages reference the typed models under `projection/public_rules`.

### Persistence and migrations

`repositories/` contains all application SQL and converts SQLite rows into domain objects or
purpose-specific read rows. Services and routes depend on repositories rather than embedding SQL.

`infrastructure/domain_schema.py` contains the baseline schema retained for compatibility.
Numbered migrations under `infrastructure/migrations/` evolve existing runtimes. The migration
runner records applied versions in `schema_migrations`, validates recorded names, and commits each
migration separately. Startup also performs explicit data repairs and balance recalculation through
`services.runtime.database_initialization`.

Authoritative monetary facts use integer-cent columns and are converted to `Decimal`. Some legacy
`REAL` columns remain for compatibility and direct inspection.

### Application services and read models

`services/` coordinates workflows and builds read models. Examples include transaction balance
recalculation, reconciliation checkpoints, dashboard aggregation, runtime backup and restore,
public-rule catalog verification, salary projection, document parsing, and scenario cloning.

`services/accounts/` groups account aggregation, account and real-estate summaries, and fixed-term
deposit creation. `services/reporting/` owns the dashboard builder and dashboard/reporting queries.
`services/projections/` owns public-rule package verification, salary projection and scenario
cloning. `services/income/` owns source resolution, consolidated snapshots and correction validation;
`services/imports/` owns CSV ingestion, document account resolution, and tax/pension parsers;
`services/expenses/` owns factual expense workflows and statement-import coordination.
`services/transactions/` owns transaction coordination, balance calculation and reconciliation;
`services/runtime/` owns database initialization, legacy repairs and verified backup/restore.
Package initializers do not eagerly import implementations. Only `__init__.py` remains at the
service package root. Callers use canonical imports without
legacy aliases; these directory moves do not change HTTP or persistence contracts.

Read-oriented services such as `DashboardQuery`, `AccountSummaryQuery`, and
`RealEstateSummaryQuery` assemble presentation data without moving SQL out of repositories.

### Web and browser presentation

`web/` contains Flask blueprints and HTTP serialization. The shared `model` blueprint is assembled
from focused account, people, real-estate, reporting, and transaction route modules. Separate
blueprints own pages, dashboards, income records, public rules, help, institutions, and employment
projection.

`templates/` contains server-rendered HTML. `static/` contains framework-free browser modules,
with reusable modules for API calls, rendering, form state, dialogs, ownership, and help. Browser
tests use Node's test runner and jsdom. Shared localization, value formatting, HTML, form state,
account-type labels and income-source labels live under `static/shared/`. The accounts workspace
uses `static/accounts/`, the dashboard uses `static/dashboard/`, and household setup uses
`static/setup/`. Transactions and reconciliation UI modules use `static/transactions/`;
connection controls and their button-action helper use `static/connections/`. Income and corrections
use `static/income/`; expenses use `static/expenses/`; salary projection uses `static/projections/`;
and the shared help drawer uses `static/help/`. Only the classic CSRF script and stylesheet remain
at the static root. There are no legacy ES-module URL aliases.
Syntax and coverage checks traverse browser modules recursively and verify executed coverage
for every module.

The opt-in Sage foundation lives in `static/shared/ui.css`, loaded after the legacy stylesheet
by adopting surfaces. Its `fv-ui` scope and `fv-` components do not restyle unmigrated pages.
`static/shared/dialog.mjs` wraps native modal dialogs for explicit invoker/fallback focus return;
existing legacy dialogs are not automatically migrated. Component usage and the disposable
synthetic reference are documented in `docs/design/ui-foundation.md`.

Assets adopts that foundation through `static/accounts/accounts.css` and the shared native-dialog
helper. `static/accounts/asset-dialog.mjs` coordinates existing hidden-state consumers and restores
focus to replacement Add/Edit controls after refreshed tables. Field templates are grouped in
`templates/_asset_dialogs.html`; payload construction, ownership and balance calculations remain
in their existing modules. Other legacy modal families are unchanged.
The shared `static/shared/table-density.mjs` adapter restores and saves Assets density
in browser-origin local storage, independently of runtime financial records or text size.
Storage denial falls back safely without preventing current-page interaction.
Application-wide text size is separate: `infrastructure/appearance_preferences.py`
persists a validated Small / Normal / Large selection atomically in each runtime's
`appearance.json`. Flask exposes it to all page roots before first paint. The
CSRF-protected Settings form changes only that preference; relative CSS root sizing
scales shared typography without changing financial records, locale or table density.
Verified runtime backups include the optional appearance file; restoring an older
backup without it returns to the Small default, with the prior preference retained
in the normal pre-restore safety backup.
Assets distinguishes loading/error state from successfully loaded empty data. Its
post-save callback reports read-refresh failures independently of committed mutations,
with read-only recovery rather than resubmitting the save.

Transactions adopts the same foundation through `static/transactions/transactions.css`,
with an independent density preference and shared native dialogs. Selection review and
server-requested confirmation remain client presentation around the existing import endpoint;
there is no separate dry-run parser API. Busy mutation guards prevent concurrent submits,
and successful writes are reported independently of subsequent read refresh failures.
See `docs/design/transactions.md` for the lifecycle and acceptance boundary.

Income adopts Sage styles through `static/income/income.css`. Its feature-local
`income-dialog.mjs` adapter wraps the shared native controller for pending-state
locking, refreshed-action focus return and in-modal help from the existing help API.
The snapshot and corrections keep their existing APIs and financial contracts.
Read-refresh failures are separate from committed saves. See `docs/design/income.md`.

Expenses adopts the shared foundation through `static/expenses/expenses.css` and
native dialogs in the existing feature module. Server-rendered summaries retain the
repository's factual/estimated distinction. Manual/category edits use existing JSON
validation endpoints before read navigation; category-management context is retained.
Statement previews and confirmations retain their provider-neutral service contracts.
See `docs/design/expenses.md` for queue, overlap and recovery behavior.

Employment projection adopts the same foundation through
`static/projections/salary-projection.css`, retaining its existing APIs and financial
service. The feature module uses the shared native dialog for scenario cloning and
separates mutation failures from read-refresh recovery. Personal and spending drafts
are edited separately to preserve unsaved inputs. See `docs/design/employment.md`.

Administration and reference pages opt in through `fv-admin` and the shared
`_administration_head.html` partial. `static/administration/administration.mjs` adds
component classes and labelled table-scroll regions, including dynamically rendered
controls, without making HTTP requests. Setup and Connections retain their existing
controllers. An unavailable provider's Retry status action only repeats discovery and
status reads. See `docs/design/administration.md` for the acceptance boundary.

The shared side-menu partial adopts those tokens through `static/shared/navigation.css`.
A native `details`/`summary` disclosure provides collapse/expand semantics without JavaScript,
with semantic navigation groups and `aria-current` links. It starts expanded on each page load;
expansion is not persisted. Narrow layouts place the navigation above the workspace, with wrapped
groups instead of a horizontally scrolling strip. Navigation adoption does not itself restyle
feature content.

The financial overview adopts the shared foundation through the scoped
`static/dashboard/dashboard.css`. Its browser adapter retains the existing dashboard API;
missing amounts remain unavailable, and failed loads clear every dependent panel rather than
leaving partial results or loading labels. Other workspaces are not implicitly restyled.

The shared help API combines core articles and provider contributions under stable category IDs.
The help drawer renders expandable category ancestry, preserves category paths in search, and
expands the branch selected by page-level or contextual help. Provider hierarchy metadata is
adapted in the help route; browser rendering does not contain institution-specific branches.
When no valid contextual article is supplied, selection follows the first article in the rendered
category hierarchy, not the lowest article order across unrelated categories.
Full help adopts Sage styling and the shared native-dialog controller, including
top-layer stacking and invoker focus return. Search and article navigation preserve
the existing catalog and per-field language metadata. Feature-owned inline import
help stays within its dialog. See `docs/design/help.md` for the interaction boundary.

`localization/` provides a registry-backed presentation service with JSON message catalogs,
deterministic locale fallback chains, and a per-runtime language preference. Flask exposes the
selected locale, text direction, supported locales, translation function, and every browser
catalog required by the selected locale's fallback chain to templates. Framework-free browser
modules use the shared `static/shared/i18n.mjs` contract for lookup, interpolation, deterministic
fallback, and visible missing-key markers. The browser catalogs cover the primary dynamic
workflows; core help navigation, tooltips, and guidance use locale catalogs with per-field
fallback and resolved-language metadata. Provider help uses optional per-provider locale
dictionaries through the same resolver. Import guidance, display labels and About income,
tax-notice, public-pension, expense and institution module names reuse that presentation adapter
without replacing original provider identity or provenance. About names carry the resolved field
language, including when a blank or partial translation falls back to the original name.
Public-rule jurisdiction tabs reuse the province catalog and a federal label, while stable
jurisdiction codes, navigation destinations and verified rule packages remain unchanged.
Owned validation exceptions carry stable codes and interpolation values to HTTP adapters, which
resolve localized messages and language metadata. Non-HTTP callers retain original diagnostic text.
Financial browser displays use shared Intl-based value helpers. Server-rendered expenses and
public tax rules use the Decimal-based `localization/value_formatter.py` adapter and offline
Babel CLDR locale data exposed through the Flask template context. These presentation adapters
do not change domain calculations, persisted values, input syntax, or raw source evidence.

The pytest acceptance suite runs headless Chromium against an isolated temporary synthetic runtime
to exercise localized interactions and RTL layout/focus. Playwright is development-only; the
production browser code remains framework-free. See `docs/localization.md` for the acceptance
scope and contributor installation instructions.

### Institution and ingestion adapters

`institution_support/` defines institution identity, document importer, CSV parser, help,
connection, and repair contracts. `institutions/` contains self-contained provider packages. The
registry discovers modules in name order and validates names, importer identity, and CalVer
versions. An institution can own document detection, parsing, import services, help, transaction
repair, and optional live connection routes.

`ingestion/` provides institution-neutral PDF and CSV handling, raw source retention, transaction
matching, deduplication, row writing, and reconciled-period guards. Institution parsers normalize
input; institution import services persist through repositories.
The shared PDF reader turns library failures into input errors at the extraction
boundary. Parsers that use it need no version-specific pdfplumber exception imports.

`ingestion/parsing/` defines the new pure transaction-parser boundary independently
of the existing writing importers. Frozen source/context/identity values and an
ordered parsed document retain original evidence, normalize dates to ISO calendar
dates and require integer-cent money. Printed source balances distinguish `None`
from zero. The parser protocol accepts no connection or runtime dependency; adapter
purity still requires implementation review and tests. These contracts are not a
complete financial-effect proposal or authorization to apply a document. Account
resolution, provider-specific non-transaction evidence and confirmation remain
separate work under IMP-01 (#112).

`GenericCsvParser` and the RBC-owned `RbcTransactionCsvParser` implement this new
boundary without changing the legacy CSV importer. They reuse existing layout
parsers and raw rows, deriving cents from original decimal source text instead of
the legacy float amount. RBC returns `None` for unrecognized layouts so a caller
can try the generic parser; recognized malformed RBC files still fail. They are
not yet wired into transaction routes or registered as complete preview adapters.

`TransactionAnalysisRepository` opens a dedicated SQLite `mode=ro` connection and captures
account, batch, integer-cent ledger and active checkpoint facts in one read
transaction, closing it on success and failure. `TransactionAnalysisService` consumes that
snapshot and parsed evidence to return immutable per-row matching and locked-period
decisions. It compares equivalent ISO calendar forms without rewriting legacy
dates. For ordered CSV, EQ PDF and RBC deposit PDF selections, the same read
transaction captures the selected balance anchor, eligible rows and their raw
provenance. A deposit selection also captures existing statement periods, repeat
reconciliations and the balance observations of any original account a repeat
can refresh. The fingerprint includes each observation's replacement key and
exact monetary values.
Analysis carries new rows, shared running-balance updates and exact checkpoint
rechecks forward in memory. Exact-file matches retain stored batch provenance or
reference the earlier proposed file in the selection. New transaction references
are local to the proposal. A fingerprint identifies the committed inputs to the
analysis. The service invokes no writing importers or guards. HTTP delivery and
confirmation remain separate work.

`EqTransactionPdfParser` shares the EQ monthly statement layout with the legacy
importer. It derives integer cents from the printed text and keeps the page, line
and legacy raw-row fields for provenance. It is available for explicit-account
analysis. When both the statement and the selected account have numbers, the
analysis compares their digits. The parser is outside automatic PDF detection.

`RbcGicHistoryParser` captures the original TFSA or RESP GIC history, account and
certificate identity, closing amounts and ordered activity for the GIC and its
savings account. Both sources share one parser with the direct import adapter.
The evidence retains printed cents including an explicit zero, while the legacy
adapter supplies the existing dollar fields. The GIC history account planner
reads committed batch matches, destination accounts, and the parent ownership
needed for new children in one read-only SQLite transaction. New child references
point to the first file that proposes them. Existing children retain their owners.
An ownership copy preserves the stored share and person ID values, including
an empty owner set. The direct importer shares the parent validation and child
terms, and writes the child and owner copy in the same transaction as the batch,
activity and snapshots. Ordered GIC history analysis reads the account plan and
all affected ledgers in one SQLite snapshot. It applies duplicate and checkpoint
rules to both legs, proposes closing snapshot upserts, and carries the child and
selected-account rebuilds forward to the next file. Exact repeats retain the
original batch count and only rebuild the selected account. Direct GIC activity
writes use parsed cents while preserving the legacy raw rows.

RBC TFSA investment statements and maturity notices share immutable parsed
evidence between direct import and ordered analysis. The read-only analysis uses
one SQLite snapshot for bank transactions, batch receipts, linked GIC records,
legacy term deposits, snapshots and owners. It tracks the separate GIC matching
rules and recalculates the parent ledger with the balance-source policy that
applies after the proposed statement. It distinguishes printed savings balances
from the running balances the importer actually stores.

Achieva GIC statements share cent-exact evidence between the writing importer and
read-only analysis. Both resolve a selected linked child to its parent and match
the statement title against children in account ID order. The ordered analysis
can reuse an earlier proposed child and fingerprints the batch receipts, ledgers,
snapshots and owner facts from one SQLite read. It distinguishes the destination
GIC from the selected ledger the transaction route rebuilds. Child creation and
owner copying commit with the statement effects.

Manulife RRSP analysis shares statement parsing with direct import. It retains
cent-exact opening and closing values and distinguishes statement-derived
activity subtotals from calculated ledger balances. A repeat can upsert holdings
for the account stored on its batch using the submitted filename. The read
snapshot covers that account's affected holdings even when a different ledger is
selected for balance rebuilding by the route.

The detailed provider contract and extension procedure are maintained in
`institutions/README.md`.

### Other extension registries

- `account_types/` discovers account-type metadata providers such as non-registered, TFSA, RRSP,
  and RESP.
- `income_sources/` registers tax-return import sources. UFile is currently the implemented source.
- `tax_notices/` registers CRA and Revenu Québec notice parsers.
- `public_pension_sources/` registers public-pension statement parsers. A Retraite Québec
  participation statement is currently supported.
- `expense_sources/` discovers household expense-statement providers. Hydro-Québec electricity
  bills and the verified two-page bilingual Énergir gas-bill layout are supported.
  Énergir cross-checks its current gas-period subtotal, taxes, total and three period references
  with the inclusive day count. Payment balances are not expenses. Bundled rental, equal-payment,
  corrected and unverified layouts are rejected rather than combined into fabricated periods.
  Montréal annual municipal-tax accounts support verified English and French two-page layouts:
  full-year dates, charge lines and two installments reconcile to the annual billed obligation.
  Property location is read from its labelled PDF column, separate from debtor names;
  the user confirms identity, category and real-estate association. Payment coupons,
  optional interest-bearing plans and assessed property values are not imported as expenses.
- `projection/rule_update/` uses an explicit provider registry for official public-rule retrieval.

The institution, account-type, and expense-source registries use package discovery. Income,
tax-notice, public-pension, and public-rule providers are currently assembled explicitly in their
registries.

The [ARCH-01D provider review](structure/arch-01d-provider-review.md) documents why institution,
account-type, expense-source, income-source, tax-notice and public-pension packages and contracts
remain separate, the shared mechanisms already in use, and the observed policy differences.
Public-rule providers are outside that review's scope. It makes no provider relocation or
runtime change.

## Public financial rules

`projection/public_rules/` defines typed Pydantic models for annual jurisdiction rule sets,
brackets, parameters, source provenance, rounding, indexing, and projected-rule assumptions.
`projection/rule_update/` retrieves official source artifacts and writes deterministic packages to
`public_rules/<year>/<jurisdiction>/`.

Each package includes original source artifacts, hashes, a manifest, and canonical normalized JSON.
`PublicRuleCatalog` verifies paths, source hashes, manifest identity, and rule-set hashes when
loading. A normalized package is usable by calculations only after its exact content hash has been
approved in the runtime database.

## Factual records and projections

Factual assets, transactions, balances, ownership, annual income, assessments, registered-plan
room, and pension statements are stored independently of scenario assumptions.

Factual expenses are stored as dated evidence under user-defined required or discretionary
categories. Each record snapshots its category name and classification, may identify a person,
account, or real-estate association, and keeps import-batch and parser provenance when created by a
source module. The generic import service detects a provider for preview and re-detects and parses
the uploaded bytes during confirmation; extracted amount and period evidence are not accepted from
the browser. Stable expense identities distinguish separate streams such as Hydro and Energir
within the same Utilities category. Potential overlaps within one identity block the
annual factual total until every candidate has an explicit include or exclude decision. Repeated
source hashes enter the same review workflow even when editable identity fields differ. Recorded
totals remain factual; recurring statement periods can also produce a separately labelled
seasonal estimate from current actuals and an explicitly inflation-adjusted, complete
preceding-year baseline. Import providers must classify the amount basis explicitly. Scenario-level
household expense plans remain separate projection assumptions.
Imported expense deletion is a service transaction guarded by a record fingerprint and
repository writer lock. Repository cleanup preserves shared import batches and explicit
exclusions, recalculates only affected overlap flags, and removes only orphaned metadata.

The consolidated income and tax read model resolves each same-year concept through assessment,
filed-return, and supported annual-record precedence. Factual corrections are separate append-only
revision streams above that resolver. Their stored source snapshots preserve audit history, while
review status is derived by comparing the stored fingerprint with the currently resolved source.
A domain-level concept catalog supplies the supported keys, labels, and annual-record mappings to
source resolution, correction validation, API output, and the snapshot presented by the browser.
The Income page can select a retained tax year and manages the append-only correction lifecycle,
including source-change review and revision-history presentation.

The implemented projection slice is employment and disposable income. `SalaryProjectionService`
combines a factual annual employment record or baseline, scenario settings, annual overrides,
approved public rules, salary growth, retirement-date proration, payroll contributions, and tax
calculation. Projected rows retain the public rule year and whether an older approved rule was held
constant.

The broader retirement schedule described in `docs/retirement-projection-concepts.md` is not yet
implemented. There is not yet a general registry that composes multiple projection algorithms over
different periods.

## Import integrity and reconciliation

Imports retain batches, hashes, and raw rows before producing normalized transactions. Matching
uses source content and occurrence counts so overlapping or repeated downloads do not silently
duplicate transactions. Known balances and statement reconciliations anchor calculated running
balances. Importing into a reconciled period is guarded and can mark the checkpoint for review.
The transaction service selects eligible ledger rows and the latest snapshot, calls the
shared running balance calculation in `ingestion/running_balances.py`, and persists its
returned updates. The calculation accepts canonical rows in descending date and ID order
and uses Decimal arithmetic on authoritative cents. A printed balance anchors earlier rows
and is excluded from the updates.
The reconciliation service passes active checkpoints and ledger amounts in cents to
`domain/reconciliation_period.py`. The shared calculation compares inclusive period
counts and totals and returns checkpoint IDs and cent differences. The service
persists those decisions, while a preview caller can use the same calculation over
proposed ledger rows. Public reconciliation amounts retain their numeric dollar format.

RBC deposit statements supply an account number, inclusive period, reported balances
and optional deposit and withdrawal totals. Their parser preserves those facts
in cents with the original PDF identity. The direct importer combines the parsed
summary with exact ledger totals and accepts a difference of at most one cent
when the period contains transactions. A stored repeat refreshes the reconciliation's
account from its saved closing cents. Snapshot provenance includes the submitted
filename, so a renamed repeat can add an observation for the same date.
Ordered preview analysis models those upserts and running balances in memory,
including a separate rebuild of the selected account when the repeat targets a
different account. A new matched statement supersedes active checkpoints with
ends inside the statement period and proposes a replacement checkpoint. A
different file for an already recorded account and period fails analysis in
line with the reconciliation table's uniqueness rule.
Each occurrence matcher captures the starting account transaction ID, so lazy
queries for later identity variants cannot match rows inserted earlier in the same
file. Subsequent files get a fresh boundary that includes prior committed rows.

Questrade is the only live account connection. It supports multiple named authorizations,
encrypted tokens, incremental activity synchronization, overlap lookback, and explicit historical
re-fetch.
Status reads use saved authorization metadata only and never refresh tokens. Synchronization
refreshes only its selected login, so another login's refresh failure cannot block it. Expected
refresh failures carry safe error codes to localized HTTP adapters; saved credentials survive
failed refreshes. The Connections UI isolates unavailable providers and retains explicit sync
and reconnect controls for saved authorizations.
Bulk synchronization skips unavailable providers and reports each outcome independently, retaining
successful summaries even if another synchronization or the subsequent status reload fails.
During a synchronization, a failed unauthorized-response refresh is retained for that login:
remaining components do not retry remote calls, and component errors retain their safe refresh
code for localized API guidance and subsequent status reads.

## Test and quality architecture

Python unit and integration tests live under `tests/`. Browser behavior tests live under
`tests/js/`. Development-only generators under `devtools/synthetic/` exercise imports without
committing private documents. Their package initializers are non-eager; production modules do not
import them. Resource lookup is repository-relative, while runtime destinations retain caller-relative
path semantics. See `README.md` for repository-root module commands.
The project enforces branch-aware Python and JavaScript coverage floors of at least 80
percent, plus Ruff, mypy, Bandit, dependency audits, and dedicated integration-coverage targets.
The exact commands are maintained in `Makefile` and summarized in `README.md`.
Service coverage filters include nested packages. The service coverage sentinel reads the main
and integration XML reports and requires executed function bodies and, where present, branches
in each capability-grouped implementation. Fresh-process tests check non-eager package imports,
canonical dependency identity, use-site patches and application startup in both import orders.
Document-provider tests also verify that registry-bound parser instances and detection functions
use the canonical implementations and that dependency patches reach those retained parser bindings.
The integration run includes backup/restore tests, including the root CLI round trip. Its existing
backup-specific aggregate coverage exclusion names the canonical runtime service path; the
executed-coverage sentinel still verifies every grouped service in both reports.
The synthetic-tool coverage sentinel uses the same executed-function/branch checks for all four
relocated generators in both reports. CLI and fresh-process tests cover unrelated working
directories, import side effects, no-overwrite/private-runtime guards and repeatable seeding.

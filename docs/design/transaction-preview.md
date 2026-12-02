# Transaction import preview design (IMP-01A, #150)

Parent: [IMP-01, #112](https://github.com/colleeseum/ForeView/issues/112).
Status: reviewed design, merged in PR #151. This document does not describe an
implemented preview API or change the existing direct-import workflow.

## Outcome and delivery boundary

Show parsed financial proposals before confirmation. Selecting filenames is not a
parsed preview. Preview and cancellation must not create accounts, batches, raw
evidence, transactions, balances, GICs, account ownership, investment holdings or reconciliation changes.

Implementation spans provider parsing, shared analysis, transaction ownership and
browser workflow. Deliver those as separate atomic children of #112, each with
its own PR. Keep existing imports operational while provider adapters migrate.
Do not expose a format as preview-capable until its full proposal can be reviewed
and confirmed without falling back to a writing parser.

## Verified current boundaries

The inventory comes from the provider registry and the implementation at the start
of #150; provider discovery remains authoritative when implementation starts.

| Path | Current behavior relevant to preview |
| --- | --- |
| `web/transaction_routes.py` | Reads file bytes, detects providers, resolves accounts, calls writing importers and recalculates balances. Some confirmation responses return from inside a connection context after earlier files have run. This is not an atomic preview boundary. |
| `services/imports/csv_import_service.py` | Selects institution CSV parsers or the generic parser, then writes a batch, raw evidence and deduplicated transactions inside its own transaction context. |
| `services/imports/document_import_account_resolver.py` | Resolves statement identity and can create an account after approval. Split read-only resolution from creation. |
| `ingestion/statement_row_writer.py` | Writes raw rows and transactions, then checks reconciled periods. Preview must use separate read-only analysis, sharing matching policy without invoking this writer. |
| Institution import services | Own transaction contexts and can store snapshots, GIC/account changes, investment holding upserts/deletions and reconciliations in addition to transactions. These effects must all appear in the proposal, including writes on duplicate-file paths. |

| Source | Formats that need explicit adapters |
| --- | --- |
| Generic CSV | Date/Amount format; existing selected account required. |
| RBC CSV | Institution-specific CSV with generic fallback when not recognized. |
| EQ | Legacy PDF fallback outside the registered importer list; preserve explicit-account behavior and detection failures. Do not silently remove it during registry work. |
| RBC | Deposit statement, TFSA statement, GIC history and RESP GIC history. Include child GICs, copied parent ownership on new children, snapshots and parent balance-includes-children changes where applicable. |
| Achieva | GIC PDF, including account/term-deposit metadata, balances and copied parent ownership on new children. |
| Manulife | RRSP statement, including snapshots and holding upserts. An already-imported file can still upsert holdings in its stored batch's account. |
| Sun Life | RRSP statement and transaction history. A new statement deletes the valuation date's existing holdings and replaces them, as well as storing its closing snapshot; an already-imported statement skips these writes. |

Questrade live synchronization is outside #112. Its presence in the institution
registry does not make it a document-preview source.

## Proposed parse, analyse and apply contracts

1. **Parse bytes without persistence.** Provider adapters accept immutable content,
   filename metadata and parsing context, never a database connection. Return frozen
   values and tuples: source identity/version, account identity, transaction rows,
   printed balances, statement periods and additional proposed effects, including
   holding additions, updates and deletions with their account/valuation-date scope,
   and child-account ownership assignments with source parent, person IDs and shares. Keep raw
   evidence and source-language text distinct from translated labels. Preserve row
   order and occurrence identity used by existing deduplication contracts.
2. **Analyse against a consistent read snapshot.** A service coordinates repositories
   that read account resolution, batches, matching transactions, snapshots and
   checkpoints. Determine exact-file duplicates, overlapping rows, new-account
   proposals and reconciled-period warnings. Maintain a cumulative in-memory state
   over that snapshot, applying every earlier file's proposed effects in selection
   order before analysing the next file. This includes account creation/metadata,
   ownership assignments, transactions and matching occurrences, batches, raw evidence, balance anchors
   and rebuilds, GICs, holdings and reconciliation/checkpoint changes. Duplicate
   matching alone is not sufficient. No repository writes.
3. **Return a proposal.** Include per-file status, proposed account, dates,
   descriptions, signed amounts, source balances and all additional effects.
   Distinguish unknown values from explicit zero. Separate printed source balances
   from recalculated balances. Block confirmation for unsupported/failed files
   rather than silently confirming only a subset of the reviewed selection.
4. **Apply only after confirmation.** Revalidate, then use the existing repository
   and financial policies to persist precisely the reviewed proposal. All writes
   belong to the confirmation coordinator's transaction. Provider parsing and
   apply helpers must not commit independently.

Authoritative money uses integer cents and Decimal; dates use canonical ISO dates.
SQL remains in repositories/migration infrastructure. Retain existing raw source
tags, parser occurrence semantics, ownership/account links and source provenance.

For a new Achieva/RBC child GIC, analysis must propose the parent ownership rows
that the current importer copies, including person IDs and exact persisted shares.
Include those assignments in the reviewed account-creation effects and confirmation
transaction. Preserve each provider's empty-owner validation and copy/replace
semantics; do not fabricate a sole owner or overwrite an existing child's ownership
when the legacy path would leave it intact. Later files must resolve the proposed
child and its ownership from cumulative state rather than create another child.

Before declaring an adapter complete, audit every repository read and mutation on
its new-file, duplicate, existing-child and error paths. Maintain an explicit mapping
from each call to its state-fingerprint dependency and proposed/apply effect or
document why it has no financial effect. The examples here are not an exhaustive
substitute for that audit. Include inherited metadata such as account type, tax
treatment, child matching keys and interest-rate changes, not just transaction rows.

For example, an RBC CSV followed by its deposit statement must analyse the statement
against the CSV's proposed transactions and resulting balances. Show the resulting
transaction count, net change, difference and reconciliation/checkpoint proposal,
not a pre-selection `no_matching_transactions` result. Reordering or removing files
invalidates the preview and recomputes the entire ordered selection. Confirmation
must execute that same effect sequence within its single transaction.

An exact-file duplicate is not automatically a no-op: Manulife can refresh holdings
and an RBC deposit repeat can refresh the saved reconciliation's closing snapshot
and running balances. Enumerate
those effects and their stored target account explicitly rather than hiding them
behind a duplicate count. A duplicate file with no effects remains a no-op. Read-only
analysis must model each provider's existing duplicate behavior without performing it.

Do not implement preview by calling current importers against the live database
and rolling back afterward: nested transaction contexts can commit. A database
copy is not a substitute for exposing a complete parsed proposal and write set.

## Proposed preview lifetime and binding

- A preview is valid for **15 minutes** from server issuance. Use the existing
  application signing facilities with a purpose-specific salt and version; no new
  crypto dependency or custom signature algorithm. Restart/key changes may
  invalidate outstanding previews and require analysis again.
- Bind signatures and receipts to the runtime as well as their purpose. A shared
  configured application secret must not allow a development preview to authorize
  writes in a production runtime. Keep runtime paths out of tokens and responses.
- Keep selected file bytes in browser memory. Do not upload them into a persistent
  preview store or retain them on disk across requests. Any temporary multipart
  spooling must follow the existing request lifecycle and be removed when the
  request closes; it is not preview storage. Cancellation clears the preview and file
  selection. Do not put documents, proposal contents or tokens in browser storage,
  URLs, analytics or logs.
- The server issues an authenticated token binding ordered content hashes,
  filenames used by parsing, selected account mode/ID, parser identities/versions,
  canonical proposal digest, relevant state fingerprint and expiry. It must not
  trust amounts or account choices returned unsigned by the browser.
- Fingerprint all state that can change the proposal: resolved account identity and
  relevant metadata, account-creation lookup results, shared file-hash matches,
  parent ownership rows and referenced person existence for copied ownership,
  transaction matching occurrences, balance anchors, related GICs, affected holdings
  and active checkpoints/reconciliations. For holding replacement, fingerprint the
  entire account/valuation-date set, including absence, so concurrent additions,
  edits or removals invalidate the proposal. Preserve holding keys, units, prices,
  market values, allocation and provenance in effects and parity checks. Define the exact repository read set with each provider adapter;
  reject adapters with unrepresented effects.
- For child creation, fingerprint the complete parent owner/share set, including
  absence, and relevant child identity/existence. A changed, removed or added owner
  or a concurrently created matching child requires fresh analysis and approval.
  Do not silently recopy the current ownership at apply time over the reviewed set.
- The state fingerprint binds the persisted starting snapshot. The proposal digest
  binds the ordered cumulative effects derived from it. Reanalysis at confirmation
  and under the writer lock must rebuild that same cumulative state, not independently
  analyse each file against the unchanged database.
- Parse first, then perform analysis in a consistent, short-lived read snapshot.
  Close that snapshot before returning; never hold a transaction across user review.

Confirmation resubmits the original file bytes and token. Check CSRF, signature,
version, expiry, file order/content, account selection and parser versions, then
reparse and recompute the proposal. A changed fingerprint or proposal requires a
new preview and renewed approvals. Never silently apply a revised proposal.

## Confirmation, transaction and retry behavior

- Sign the individual new-account and reconciled-period effects that require
  approval. Confirmation supplies explicit approval choices for exactly those
  signed effects; issuing a preview token does not itself grant approval. A generic
  flag cannot approve a different account or newly discovered checkpoint change.
- Validate the entire file set before writing. Acquire the repository-managed
  writer lock, re-read the relevant state, and compare the fingerprint again to
  close the analysis/write race. Account creation and copied ownership, batches, evidence, transactions,
  snapshots, GIC changes, holding upserts/deletions, balance rebuilds, checkpoint updates and the confirmation
  receipt commit together. Any failure rolls the entire confirmation back.
- Allocate a server-generated confirmation identity when previewing and bind it in
  the token. Persist a uniquely constrained receipt only when confirmation commits.
  Replays of that identity and identical reviewed content return the original
  receipt/result, without repeating writes. A conflicting payload is rejected.
  Exact-file hashes alone are not sufficient confirmation idempotency.
- Check for an already committed receipt before treating its own writes as a stale
  preview. Expiry prevents a first mutation; an authenticated retry of a committed
  confirmation can recover its receipt without applying anything again.
- On an uncertain network outcome, the browser reads confirmation status. It must
  not automatically repeat a write without the idempotency contract. After a known
  commit, retry only read-side refreshes and keep stale totals unavailable.

The receipt schema needs a new append-only migration. Existing applied migrations
and historical import rows remain unchanged. No retained preview table is required.

## API and browser behavior

Add separate preview, confirm and receipt-read endpoints when the backend contract
is ready. Keep existing CSRF enforcement. Return stable localized error codes for
expired, altered, stale, unsupported and invalid previews. Preserve original source
descriptions/language; translate UI labels and owned validation only.

The browser moves through Selected files, Analysing, Review, Confirming and Committed
states. Preserve multi-file/directory selection, order and recoverable drafts. Show
account creation and reconciled-period approvals alongside their affected effects.
During requests, prevent duplicate submission and unsafe dismissal. After commit,
update rows/summaries in place and preserve filters, scroll and focus.

Use existing dialogs, disclosure and icon components. Primary Preview/Confirm and
Cancel retain labels. English/French, registered fallback and RTL follow existing
localization contracts. Preview help must describe actual capabilities, including
formats not yet migrated, without describing direct import as preview.

## Proposed implementation batches

Create and add each implementation child to the Project before starting its code.
IMP-01B (#152) separates the immutable parsing contracts into their own atomic
batch under `ingestion/parsing/`. Generic/RBC CSV analysis and parity follow those
contracts without exposing an incomplete preview UI. Provider-specific effects
must extend the evidence model before their adapters are considered complete;
transaction rows alone do not represent holdings, ownership or account changes.
IMP-01C (#154) supplies the pure generic/RBC CSV adapters before database analysis.
They reuse current layout parsing and its raw evidence, but normalize money from
the original decimal text. They reject invalid/non-finite money and invalid dates;
the legacy direct-import path remains unchanged. These adapters are not registered
as complete preview providers and cannot authorize writes.
The new adapters reject ragged rows, ambiguous headers and malformed quoting as
`ValueError` before legacy normalization; explicit empty cells remain valid.
RBC transaction evidence additionally requires non-empty matching account digits.
These stricter malformed-input checks do not change the legacy direct importer.
IMP-01D (#156) adds single-document transaction analysis with a dedicated read-only
database snapshot, occurrence decisions, exact-file provenance and locked-period
warnings. Equivalent legacy ISO dates compare by calendar day without mutation.
Existing import matching also captures its starting ledger boundary to avoid
counting a row newly inserted in the same file when a later row uses a different
printed-balance key. IMP-01G (#166) adds ordered CSV analysis for one existing
account. It applies proposed inserts and the shared running balance and checkpoint
calculations in memory after each file. Repeats within a selection reference the
first proposed file and use its imported row count. New transaction references
are local to the proposal. The state fingerprint describes the committed starting
facts for the selected account and file hashes. Confirmation must bind the
ordered proposal and its fingerprint together.

IMP-01H (#168) extends the same ordered analysis to EQ monthly PDFs for an
explicitly selected existing account. The adapter shares the EQ layout parser,
normalizes the printed amounts to cents and retains page/line evidence in the
legacy raw-row shape. Check the account digits when both sides supply a number.
On a new file hash, the proposal retains the evidence for overlapping rows too,
because the EQ writer stores those raw rows without inserting duplicate
transactions. Exact-file repeats retain the first batch's imported row count
and can still trigger a balance rebuild through the shared analysis. PDF
auto-detection does not include this fallback.

| Batch | Independently reviewable outcome | Dependency |
| --- | --- | --- |
| Shared parsing contracts (#152) | Immutable source/context/parser identity and ordered transaction evidence; no persistence or UI | Reviewed #150 design |
| CSV parsing adapters (#154) | Pure generic/RBC CSV evidence with layout/account/raw-row parity tests | Shared parsing contracts |
| CSV transaction analysis (#156) | Consistent read-only account/batch/ledger/checkpoint snapshot, occurrence decisions and locked-period warnings for one document | CSV parsing adapters |
| Shared balance calculation (#158) | Calculate running balance updates from ordered, eligible ledger rows in cents and reuse the calculation in the existing rebuild | CSV transaction analysis |
| Shared checkpoint recheck (#164) | Compare period totals and counts in cents and reuse the result in confirmed imports | CSV transaction analysis |
| CSV cumulative effects (#166) | Ordered effects for a CSV selection on one existing account, including balance/checkpoint changes and a starting-state fingerprint | CSV transaction analysis, shared balance calculation, and shared checkpoint recheck |
| EQ adapter (#168) | Pure EQ PDF proposal and existing import parity, including ordered CSV/EQ selections and the explicit-account fallback | CSV cumulative effects |
| RBC deposit evidence and comparison (#170) | Pure bilingual statement evidence and the same cent-exact calculation for direct reconciliation and later preview | Shared contracts |
| RBC deposit effects (#171) | Ordered deposit proposals including snapshots, reconciliation, checkpoint and balance effects for new and repeated files | RBC deposit evidence and ordered transaction analysis |
| RBC GIC history evidence (#176) | Immutable, cent-exact TFSA and RESP history with separate GIC and savings activity and legacy import parity | Shared contracts |
| RBC GIC accounts and copied ownership (#178) | Resolve existing and proposed GIC and savings accounts and fingerprint copy inputs | RBC GIC history evidence |
| RBC GIC history ledger effects (#180) | Propose transactions, balance snapshots and reconciliation changes for the ordered destinations | RBC GIC accounts and copied ownership |
| RBC TFSA investment adapters (#182) | Annual statement and maturity notice proposals including child accounts, copied ownership and snapshot semantics | Shared contracts |
| Achieva adapter (#183) | Complete term-deposit, copied-ownership and account-metadata effects and parity | Shared contracts |
| Manulife adapter (#184) | Complete RRSP statement, snapshot and holding-upsert effects, including duplicate-file refresh parity | Shared contracts |
| Sun Life adapters (#185) | Statement/history, snapshot and valuation-date holding-replacement effects and duplicate behavior parity | Shared contracts |
| Cross-provider preview (#186) | Resolve accounts and build cumulative proposals across migrated formats | Migrated adapters |
| Confirmation and receipts (#187) | Signed binding, expiry, writer-lock revalidation, atomic apply and replay protection | Cross-provider preview |
| HTTP delivery (#188) | Preview, confirmation and receipt endpoints | Confirmation and receipts |
| Browser review (#189) | Accessible parsed review, explicit approvals, confirmation/status recovery and in-place results | HTTP delivery |

RBC TFSA investment analysis models two GIC writes per parsed certificate. The
linked account match prefers a certificate in the account number, then the
stored name or principal and start date. The legacy deposit match uses the
stored name or principal and both dates. Both searches carry changes from
earlier selected files. The read snapshot includes the destination ledger and
checkpoints, batch receipts, GIC accounts and snapshots, legacy deposits, and
parent owners and referenced people.

| Direct import operation | Proposed effect |
| --- | --- |
| Create batch and retain raw savings rows, even for overlapping occurrences | Batch count, source rows and per-occurrence duplicate decisions |
| Store savings activity and recheck reconciled periods | New transaction references, lock date and checkpoint changes |
| Set parent balance semantics and upsert the closing snapshot for a statement | Includes-children flag, closing snapshot key and replacement provenance |
| Upsert the legacy deposit and linked child | Separate target references and terms, including existing names and renewal rule |
| Copy ownership for a new child and write any child closing observation | Parent owner IDs and shares, observation key, amount, rate and dates |
| Rebuild selected-account balances | Updated balances under the post-statement source policy |
| Skip writes for exact repeats and rebuild the selected account in the route | Stored or earlier-file receipt with only selected-account rebuild effects |

Achieva GIC analysis fingerprints stored batch receipts, the selected account and
its parent and child candidates, their ledger and snapshot inputs, and the parent
owner rows and referenced people. A new file matches the first child whose
normalized title overlaps the PDF title, including earlier proposed children.
Creation inherits account classification and copies the validated owner set.
The proposal includes the rate clear, closing snapshot and lock date, raw row
retention, duplicate and reconciliation decisions, and any balance rebuild of
the selected account. Stored and in-selection repeats only rebuild the selected
ledger and retain the original batch count.

Manulife RRSP analysis fingerprints receipts, the selected ledger and checkpoints,
and all holdings on each affected account and valuation date, including empty
dates. Holding upserts still use the fund and submitted filename key. It matches
transaction occurrences by transaction type and statement-derived balance and
retains the exact decimal evidence. A new file proposes raw activity, checkpoint reviews,
opening and closing snapshots, holding upserts and the selected-account rebuild.
A repeat preserves the original batch count and can upsert holdings on the
original batch account. A renamed repeat writes to the new filename key, and
later files see earlier proposals at the same key. The route rebuild for a repeat
still targets the selected account.

Each batch includes its own relevant tests and documentation. #112 stays open until
all required formats and browser acceptance are complete. Do not close a child on
push or manually close its PR in place of a merge.

## Required evidence

- Preview/cancellation/expired/altered/stale/unsupported cases leave repository
  contents and retained evidence unchanged. Verify read-only connections cannot
  write; compare financial tables and evidence, not only transaction counts.
- Synthetic golden cases preserve existing parser detection, account resolution,
  amounts, source balances, snapshots, GIC/account metadata, copied ownership/person
  shares, investment holding
  additions/updates/deletions, duplicate occurrences and reconciliation outcomes
  for each format. Cover Manulife holding refresh on reimport and Sun Life's
  valuation-date replacement, including deletion when the parsed holding set is empty.
- Multi-file tests include duplicate content, overlapping exports, an invalid later
  file, proposed account creation and mixed reconciled-period warnings.
- Cross-format tests include RBC CSV then its deposit statement: previewed count,
  net change, difference, balance and checkpoint effects must equal confirmation's
  committed results. Cover reversed order, repeated/overlapping CSV rows, account
  creation consumed by a later file and multiple holding replacements at one date.
  Cancelling all these previews must leave holdings and all other facts unchanged.
- Inject concurrent state changes after preview and before commit. Inject failures
  at each apply stage and verify complete rollback. Replay committed confirmations
  and simulate lost responses; prove only one mutation and one receipt occur.
- Change holdings and reconciliation inputs after preview, including inserting a
  holding into a previously empty replacement scope. Require a fresh preview before
  writing. Inject a later-file failure after holding deletion and prove the entire
  selection, including earlier files and replaced holdings, rolls back.
- Cover joint-owner child creation in Achieva, RBC GIC/RESP history and RBC TFSA.
  Preview/cancel must not create owner links. Confirmed owners/shares must match
  the proposal and current import behavior; existing-child paths must preserve
  their current ownership. Change parent shares, add/remove an owner, delete a
  referenced person or concurrently create a matching child after preview and
  require a fresh preview with no partial writes. A later-file failure must roll
  back both the proposed child and copied ownership.
- With a shared configured signing secret, prove tokens and receipt identities
  cannot cross runtime boundaries. Verify temporary upload cleanup after success,
  cancellation and exceptions without retaining original files in Git or fixtures.
- Browser tests cover review/cancel, explicit approvals, stale re-preview, preserved
  files on recoverable errors, read-only recovery, narrow layouts, larger text,
  keyboard focus/Escape, English/French and synthetic RTL.
- Maintain the existing coverage floors and run applicable Makefile checks. This
  design-only batch requires document/implementation-reference review and whitespace
  checks; it does not claim any new runtime behavior or preview tests already exist.

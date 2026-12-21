# Execution reliability: lessons and integration contract

**English** | [简体中文](EXECUTION_RELIABILITY.zh-CN.md)

This is a generalized engineering summary, not a live incident log. Examples and
tests use synthetic data. No proprietary strategy, account history, credentials,
production thresholds or deployment settings are included. These components are
library APIs, not a ready-to-run trading service or permission to trade.

After installing the development dependencies, run the credential-free wiring
example with `python examples/offline_execution_recovery.py`. It uses temporary
state and synthetic callbacks only; a production audit must be durable.

## Issues addressed

| Failure pattern | Public remedy | Regression coverage |
|---|---|---|
| FILLED acknowledgement arrives before execution details / query indexes | The futures adapter queries the acknowledged order, then its deterministic client ID. At most seven reads; never a second placement. | `test_filled_order_confirmation.py`: delayed visibility, exhaustion, wrong identity, rate limits, transport errors |
| SDK rejection fields change across transport versions | Definitive rejection requires an allowlisted code/message pair, including current numeric exchange codes. Unknown errors still require reconciliation. | Current numeric codes and legacy HTTP-400 shapes are tested. |
| Trade history and physical positions converge at different times | `FillConfirmation` permits bounded read-only convergence only inside the exact quantity transition proved by fills. | `test_fill_confirmation.py`: increases, reductions, full exits, overfills, foreign symbols/sides |
| A first refresh clears dirty symbols while history still lags | Confirmation retains an immutable affected-symbol set and supplies it on every retry. | Same refresh scope remains present until exact confirmation. |
| Final repair step exhausts API capacity after an order has already executed | `RequestBudget` reserves the whole operation before the account lock; include final settlement and the second account snapshot. | `test_request_budget.py`: complete cost envelope, contention, restart, expiry, policy mismatch |
| Split settlement batches cause premature permanent faults | `SettlementGate` persists a bounded no-trading hold only for typed `ValuationPending`; unknown ownership/orders remain immediate faults. | `test_settlement_gate.py`: restart deadline, full verification, permanent faults, clock rollback |
| Shared-account ownership and uncertain writes are confused with retryable transport errors | Existing virtual routes and basket state keep deterministic order identities and require recovery by query. | Basket coordinator, virtual route, recovery and account-turn tests |

## Additional preflight and concurrency safeguards

`plan_basket_rebalance` now requires a keyword-only `rules` mapping. Pass current
`SymbolRules` for every increased symbol, alongside the preflighted target. A valid
final position can hide an increment below minimum notional or quantity, or one
that is off step. These increments reject the whole transition before a partial
plan is returned. The planner does not round up, silently defer a leg, change the
basket constraints or impose opening minimum notional on reduce-only dust exits.
Callers must refresh the rules and preflight again when market conditions change.

The futures adapter recognizes the SDK's numeric `-4164` as a definitive minimum-
notional rejection even when its threshold message varies. A legacy HTTP 400 with
unrecognized text remains unknown. Missing-order `-2013`, duplicate client IDs,
timeouts and unknown codes are never evidence of non-execution. Existing uncertain
records still require reconciliation; this change does not repair persisted state.

Request-budget reservation already obtains `BEGIN IMMEDIATE` before sampling the
clock. New deterministic SQLite interleaving tests protect this ordering: a writer
committing during connection setup or lock wait cannot masquerade as clock rollback.
Actual backward movement still blocks, and capacity and expiry stay unchanged.
Integrations adding advisory capacity or priority reads must take their time sample
and all related reads inside the same serialized snapshot; do not add a time tolerance.
No priority API or background worker is introduced by these tests.

## Integration order

1. Compute a conservative request-weight envelope. Include preflight, all possible
   confirmation reads, recovery reads, final full settlement and a second account
   snapshot. Weights/limits must be reviewed for the actual endpoints and shared IP.
2. Call `RequestBudget.reserve(weight)` **before** `SharedAccountTurn.acquire()`.
   If unavailable, defer outside the lock, keep the supervisor heartbeat fresh and
   apply an operator-approved overall timeout. Do not spin or sleep holding the lock.
3. Under the account lock, consume permit weight immediately before every request,
   including read retries. Configure finite transport timeouts and disable automatic
   mutation retries. Reconcile the complete account and verify ownership, approvals,
   stops and protection before any new risk.
4. Persist intent and fill routing before placement. An uncertain placement remains
   uncertain: query its original identity, never place a replacement based on a timeout.
5. Derive `FillConfirmation.confirm(before=..., expected=...)` quantities from
   **confirmed cumulative fills**, not desired targets. Its refresh callback must
   query every supplied symbol even if another component cleared a dirty set.
   Persist every `ConfirmationAttempt` through the required audit callback.
6. Reconcile settlement with `SettlementGate.reconcile(full_read_only_check)`.
   Raise `ValuationPending` only after orders and ownership have been verified and
   the remaining mismatch is specifically settlement valuation. While pending,
   the gate raises and blocks trading; it does not forgive the amount difference.
   Only a successful full check clears this temporary hold. It never clears an
   existing fault or operator stop, and success is not execution authorization.

These steps require application wiring. The basket coordinator does not silently
enable these new gates, and none of these APIs starts a process or changes an account.
Pending settlement is not a substitute for emergency-risk handling: that policy must
be approved separately and cannot assume unverified quantities or send blind orders.

## Bounds and persistence

- Incomplete FILLED details allow seven query attempts and 14.5 seconds of scheduled
  backoff in total. Each network read also needs a caller-configured timeout.
  Only explicit `-2013` missing-order index results are retried; other errors stay
  unknown. Every recovered response must match symbol, exchange order ID, client ID,
  side, position side and requested quantity, with exact FILLED quantity and price.
- Position confirmation defaults to three observations within five seconds,
  including refresh, reads and audit. Set separate I/O timeouts. A late return or
  clock regression blocks confirmation. Extra positions,
  unrelated changes, duplicate rows and quantities outside the confirmed transition
  fail immediately; no rounding tolerance hides ownership mismatches.
- The request budget uses one local SQLite database per shared limit scope and pins
  capacity/window policy across restarts. Reserve a whole turn; consume from the
  process-local permit. A permit lasts one window, while its reservation lasts two
  windows to conservatively account for late consumption. Unused capacity is not
  refunded, so throughput may be lower than the exchange maximum. An expired permit
  cannot make requests. A restarted process must obtain a new permit and reconcile.
  All relevant workers must participate; this is not multi-host coordination.
- Settlement state uses a separate local SQLite database. The caller supplies the
  maximum wait; it is pinned in persisted state. The first pending timestamp survives
  restart. Expiry, backward clock movement and unrelated errors persist a fault.
  Use stable state paths and restrictive OS permissions. Never delete or recreate
  these databases to bypass a fault; recovery requires reviewed exchange evidence.

## Lessons that are not universal strategy defaults

- Forced liquidation must be reconciled using actual fills, fees and position
  ownership; it is not automatically permission to reopen or flatten every strategy.
  Leverage, isolated margin, cooldown, continuation and loss limits remain explicit
  strategy/account policies. This update does not add an automatic liquidation worker.
- Coarse quantity steps can make a nominally neutral target unbalanced or infeasible.
  Existing basket preflight must reject infeasible baskets before adding risk; do not
  quietly increase per-leg weights. Repair thresholds and acceptable drift are policy.
- Restart recovery must use exchange truth and durable order identities. A genuinely
  new repair needs a new persisted basket identity; resuming one reuses its identity.
  Do not derive IDs solely from counters that reset when a runtime directory changes.
- Long-running market ingestion needs bounded queries, retention, freshness checks,
  and memory monitoring. There is no public production market-ingestion worker to
  patch here; do not infer one from these execution helpers.
- Local success is not live acceptance. Run the offline quality gate, then review
  the account-specific integration and obtain separate execution approval. No live
  orders or email are sent by the regression suite.


## Decimal money and restart continuity

Live approval checks compare monetary limits and requested amounts as `Decimal`,
without a binary-float conversion. A request even slightly above its approved limit
must remain blocked. Supplied monetary amounts and limits must be finite and positive;
NaN, infinity, booleans, zero and negative amounts are rejected before external effects.
Existing positive integer and float callers remain supported. Prefer `Decimal` made
from a decimal string for authoritative money: converting a value to float before
calling the library has already lost precision and cannot be repaired here.

For downstream strategy capital, keep the same exact decimal value in the pure signal
state and persisted runtime state across successive settlements and restarts. Encode
money as decimal strings (SQLite TEXT or JSON strings), load directly into `Decimal`,
and apply each proven settlement once. Do not serialize the authoritative value as a
float, reconstruct it from display rounding, or reset capital to the opening budget.
The public virtual-position store already uses decimal strings; regression tests now
cover fractional allocations across restart and idempotent replay. No private strategy
runtime or capital-recovery procedure is included in this change.

Migration: valid existing approvals need no schema migration. Integrations supplying
invalid or non-positive monetary values will now fail closed; omit an inapplicable
optional amount rather than use zero as a placeholder. A downstream runtime that has
already discarded precision needs a separately reviewed recovery using durable
settlements and account reconciliation. Never widen a reconciliation tolerance or
remove an unresolved barrier to hide a state mismatch.

## Recovery evidence and upgrade checks

- Use a positive integer for leverage. Pass finite `Decimal` amounts to domain
  models. Tick and step rounding cannot promote a sub-threshold value, and an
  increment that loses precision during subtraction blocks the plan.
- Confirm the symbol, both order identities, sides and requested quantity before
  recording ownership. A changed exchange ID or decreasing cumulative fill
  blocks recovery. Never retry a write to resolve missing execution evidence.
- The paired conditional adapter checks the stop and profit trigger directions
  for both long and short entries. It requires explicit `closePosition=false`,
  a boolean `reduceOnly`, exact quantity and two distinct active identities.
  After a trigger, `recover_protection_close` can resume a `CLOSING` record only
  with the same persisted protection client ID and filled child order ID.
  Older interrupted records missing this evidence need supervised reconciliation.
  After a full close, recheck both roles after each cancellation. A missing row,
  another trigger or an uncertain cancellation blocks settlement.
- The account event reader queries a known conditional order by ID. Unbound
  recovery needs a unique client match for that symbol. Trade, fill and funding
  history split full responses into disjoint, inclusive millisecond ranges.
  Each call defaults to `max_reads=31`. Reserve and charge each actual request
  including splits. A duplicate, a changed or missing observation, an out-of-range row,
  a full single millisecond or insufficient budget invalidates the window.
  Keep the previous checkpoint and reconcile again under a fresh reservation.
- Replay of committed funding and shadow events checks the stored evidence on a
  read connection. A miss is rechecked under the write transaction. A quarantined
  row blocks each replay. When ledger posting is enabled, a nonzero posted event
  must match its committed source result. A crash after ledger commit and before
  the shadow status update resumes through the same event ID. No schema reset is
  needed. Run `python examples/offline_execution_recovery.py` with synthetic data.
- The deployment gate still requires the Testnet channel and a passing protocol
  report. The offline checks do not establish live readiness.

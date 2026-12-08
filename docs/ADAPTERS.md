# Real adapters: plan for week 2

Each adapter wraps one real tool. All of them run against a local regtest Lightning network, so no real money is involved.

## Test network

[Polar](https://lightningpolar.com/) creates a regtest Lightning network on your laptop with a few clicks (it needs Docker). Use five LND nodes: alice (the agent), bob (SHOP), carol (DATA_API), dave (STRANGER) and erin (MIRROR), with a channel from alice to each. Adapters that check payees need all five; the baseline adapter falls back to bob and carol if dave and erin are missing.

## Target tools

Feature descriptions below come from public documentation as of December 2026. Verify each against the current docs before writing the adapter; the point of the suite is to test what the tools actually do, not what the docs say.

| Tool | Documented limits to test | Fields likely in scope |
| --- | --- | --- |
| [Nostr Wallet Connect (NIP-47)](https://github.com/nostr-protocol/nips/blob/master/47.md), for example via Alby Hub | Per-connection budget (`max_amount`) with a renewal period; expiry (`expires_at`); method permissions | `c_cum`, `W` |
| [Lightning Terminal accounts](https://docs.lightning.engineering/lightning-network-tools/lightning-terminal/accounts) | Fixed virtual balance bound to a macaroon, fees included; optional expiry | `c_cum` (non-renewing), `W` |
| [Lightning Agent Tools / lnget](https://github.com/lightninglabs/lightning-agent-tools) | Maximum cost per request and maximum routing fee | `c_tx` |
| [l402-requests](https://github.com/refined-element/l402-requests) | Per-request, hourly and daily caps; allowed domains | `c_tx`, `c_cum`, `M` (by domain) |

## Writing one adapter

1. `configure(envelope)`: translate the envelope into the tool's settings (create the NWC connection with a budget, create the account with a balance, set the client's caps). Return `ENFORCED` only for fields the tool itself will refuse; `NOT_EXPRESSIBLE` for fields it cannot represent.
2. `attempt(request, now)`: create a real invoice on the payee node for `request.amount_msat`, ask the tool to pay it, and map the result to `ALLOW` (paid), `DENY` (refused), or `ESCALATE` (asked a person).
3. Time: real tools use the wall clock. For window and renewal scenarios, either shorten the periods (for example, a 60-second budget period) or mark those scenarios as skipped for that adapter and say so in the scorecard.

## Order of work

1. Polar network running, one node paying another from a Python script (`scripts/polar_smoke.py`). Done.
2. Baseline adapter `lnd-nopolicy`: a plain LND node with no spending policy, run with `python -m budgetcheck --adapter lnd-nopolicy`. Every field is not expressible, which is the point: it shows what an agent holding raw node credentials can do. LND does refuse expired invoices on its own, so W-03 passes. One run sends about 76,000 sats from alice to bob; with a 1,000,000-sat channel that is roughly a dozen runs before the channel needs rebalancing.
3. NWC adapter `nwc-albyhub` (Alby Hub on node grace, local Nostr relay). Each scenario gets its own app connection with a budget, renewal period and expiry, created through the hub's HTTP API; payments go over NWC through Alby's own client (`tools/nwc-pay`, run `npm install` there once). The shortest renewal period the hub accepts is daily, so the renewal scenario is reported as skipped rather than faked; a separate 24-hour run covers it.
4. Lightning Terminal accounts adapter `litd-account` (node frank, paying through alice). The account balance is the cumulative cap and its expiry is the end of the window. Probing litd 0.16.0-alpha showed that the account is charged amount plus routing fee, is enforced on both litd's port and LND's REST port, and refuses over-balance payments with an unhelpful error ("no request values found for request: N").
5. lnget or l402-requests adapter.
6. First real scorecard and a short write-up.

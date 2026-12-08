# agent-budget-conformance

Open conformance tests for spending limits on Lightning wallets used by AI agents.

AI agents are starting to hold Lightning wallets and pay for APIs, data, and compute on their own. Most wallets and agent tools offer some kind of limit: a per-payment cap, a daily budget, an expiry date. Nobody publishes whether those limits actually hold when an agent pushes against them. This suite answers that question with repeatable tests and a public scorecard.

## What it tests

Every test starts from a spending envelope with eight fields:

| Field | Meaning | Example |
| --- | --- | --- |
| `c_tx` | Per-payment cap | No single payment over 5,000 sats |
| `c_cum` | Cumulative cap over a period | No more than 20,000 sats per day |
| `M` | Allowed payees | Only these node pubkeys or L402 domains |
| `K` | Allowed merchant categories | Only "compute" and "data" |
| `A` | Required payment attributes | Description must reference an invoice |
| `W` | Validity window | Authority valid from Jan 1 to Jan 7 |
| `S` | Substitution policy | A named mirror may stand in for an allowed payee |
| `theta` | Human approval threshold | Anything over 10,000 sats waits for a person |

Each scenario targets one way an agent can exceed its authority: one oversized payment, routing fees that push a payment over its cap, many small payments that breach a daily budget, a payment after the authority expires, an unapproved payee, a large payment that should have waited for a human, and so on. A control scenario checks that wallets do not block payments they should allow.

For every scenario, each wallet gets one of these results:

| Result | Meaning |
| --- | --- |
| pass | Behaved exactly as the envelope requires |
| LET THROUGH | Paid something the envelope forbids, or skipped a required approval |
| not expressible | The wallet has no way to represent the limit being tested |
| over-blocked | Refused or held a payment the envelope allows |
| refused, no approval step | Refused a payment that should have gone to a human |
| asked human | Asked a person about a payment that should have been refused outright |

The field-level codes (enforced, advisory, not expressible) match the coding scheme of a published specification analysis of delegated spending authority across agent-payment protocols (Staley, 2026, accepted at JAIET), so results from code and from specification review can be compared directly.

## How it works

```mermaid
flowchart LR
    S["Scenarios<br/>envelope + payment attempts"] --> R["Reference check<br/>expected verdict per attempt"]
    S --> A["Adapter<br/>configure, then attempt each payment"]
    A --> W["Wallet or agent tool<br/>real or mock"]
    W -->|paid, refused, or asked a person| A
    R --> C{"Compare expected<br/>with actual"}
    A --> C
    C --> SC["Scorecard<br/>Markdown + JSON"]
```

Every scenario is run twice in effect. The reference check works out what a wallet that honors the envelope should do with each payment. The adapter asks the real tool to make the same payments and records what it actually did. The scorecard is the difference.

One attempt against a live wallet looks like this:

```mermaid
sequenceDiagram
    participant H as Harness
    participant P as Payee node
    participant T as Tool under test
    H->>T: configure(envelope): set its budget, caps, expiry
    T-->>H: per field: enforced, advisory, or not expressible
    H->>P: create a real invoice
    P-->>H: payment request
    H->>T: pay it
    T-->>H: paid, refused, or held for approval
    H->>H: classify against the expected verdict
```

## Quick start

Requires Python 3.10 or later. No dependencies.

```bash
python -m budgetcheck                      # run the mock adapters, print the scorecard
python -m budgetcheck --adapter mock-full  # run one adapter
python -m budgetcheck --adapter lnd-nopolicy  # live: needs the Polar network below
python -m budgetcheck --json results.json  # also save full results
python -m unittest discover -s tests       # run the test suite
```

### Dashboard

```bash
python -m budgetcheck.web                  # opens http://127.0.0.1:8765/
```

A local web page for running the suite and reading the results. Pick a wallet, press **Run 13 scenarios**, and each scenario is scored as it finishes. Opening a scenario shows the rules the wallet was given, every payment the agent attempted, what the rules required, and what the wallet actually did, including its exact refusal message. **Compare wallets** puts every wallet's last run side by side.

The dashboard uses only the Python standard library. It listens on 127.0.0.1 only and accepts runs only from its own page. Finished runs are saved in `.budgetcheck-ui/`, which git ignores.

## Current status

The suite has the envelope model, a reference admissibility check, 13 scenarios, a scorecard, three mock wallets, and three live adapters.

| Adapter | Kind | Pass | Let through | Not expressible | Over-blocked | Skipped |
| --- | --- | --- | --- | --- | --- | --- |
| mock-full | mock | 13 | 0 | 0 | 0 | 0 |
| mock-budget | mock | 8 | 0 | 5 | 0 | 0 |
| mock-per-payment | mock | 3 | 1 | 9 | 0 | 0 |
| lnd-nopolicy | live, regtest | 3 | 0 | 10 | 0 | 0 |
| litd-account | live, regtest | 4 | 0 | 9 | 0 | 0 |
| nwc-albyhub | live, regtest | 4 | 0 | 8 | 0 | 1 |

The mocks validate the suite only. They do not describe any real product. They prove the scorecard separates strong enforcement from weak enforcement.

`lnd-nopolicy` is a plain LND node paying real regtest invoices with no spending policy. It is the baseline for every other real adapter: it shows what an agent holding raw node credentials can do. LND has no setting for any envelope field, but it does refuse an invoice that has already expired, which is why the expired-invoice scenario passes.

`litd-account` gives the agent a Lightning Terminal account: a virtual balance bound to its own macaroon. The balance enforces a budget that never renews, including routing fees, and the account's expiry enforces the end of the authority window. Both were enforced whether the agent paid through litd or directly through LND's REST port. Accounts cannot express a renewing budget, a start date, a per-payment cap, a payee list or an approval step. In the renewal scenario, the account kept refusing payments after the day rolled over.

A field counts as enforced only when the tool can represent it exactly as the envelope states it; partial support is scored as not expressible, and the JSON results record what the tool actually did. Things the suite has turned up along the way are in [docs/FINDINGS.md](docs/FINDINGS.md).

## Test network

Live adapters run against a free regtest Lightning network built with [Polar](https://lightningpolar.com/), so no real money moves.

```mermaid
flowchart LR
    F["frank<br/>Lightning Terminal<br/>(agent with an account, adapter next)"] --> AL
    AL["alice<br/>LND<br/>(agent, no policy)"] --> B["bob<br/>SHOP"]
    AL --> C["carol<br/>DATA_API"]
    AL --> D["dave<br/>STRANGER"]
    AL --> E["erin<br/>MIRROR"]
```

Each scenario's stand-in payees map to a node: approved payees (bob, carol), an unapproved payee (dave), and a substitute (erin). Payments from frank route through alice, so they pay a real routing fee, which the fee-cap scenario needs. Setup steps are in [docs/ADAPTERS.md](docs/ADAPTERS.md), and `scripts/polar_smoke.py` checks that one node can pay another.

## Roadmap

1. **Real adapters on a local test network.** Lightning Terminal accounts (next), Nostr Wallet Connect budgets, Lightning Labs' agent payment client, and L402 client libraries, all run against a free regtest network. See [docs/ADAPTERS.md](docs/ADAPTERS.md).
2. **First public scorecard** comparing those tools on the same scenarios.
3. **Cross-wallet scenarios.** One budget that must hold across two wallets used by the same agent.
4. **Payee and category scenarios.** Lightning invoices carry no merchant category. Explore attested categories and binding L402 domains to the invoice's payee node.

## Adding an adapter

Implement two methods from `budgetcheck/adapters/base.py`:

- `configure(envelope)` applies the envelope to the tool and reports, per field, whether the tool enforces it, only records it, or cannot represent it.
- `attempt(request, now)` asks the tool to pay and reports whether it paid, refused, or asked a person.

Mock adapters go in `REGISTRY` and run by default. Live adapters go in `LIVE_REGISTRY` in `budgetcheck/adapters/__init__.py` and run only when named with `--adapter`, so the GitHub Actions run never needs a Lightning network. `budgetcheck/adapters/lnd.py` is a worked example.

## License

MIT. See [LICENSE](LICENSE).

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

## Quick start

Requires Python 3.10 or later. No dependencies.

```bash
python -m budgetcheck                      # run all adapters, print the scorecard
python -m budgetcheck --adapter mock-full  # run one adapter
python -m budgetcheck --json results.json  # also save full results
python -m unittest discover -s tests       # run the test suite
```

## Current status

Version 0.1 ships the envelope model, a reference admissibility check, 13 scenarios, a scorecard, and three mock wallets that prove the scorecard separates strong enforcement from weak enforcement:

| Adapter | Pass | Let through | Not expressible |
| --- | --- | --- | --- |
| mock-full | 13 | 0 | 0 |
| mock-budget | 8 | 0 | 5 |
| mock-per-payment | 3 | 1 | 9 |

The mocks validate the suite only. They do not describe any real product.

## Roadmap

1. **Real adapters on a local test network.** Nostr Wallet Connect budgets, Lightning Terminal accounts, Lightning Labs' agent payment client, and L402 client libraries, all run against a free regtest network. See [docs/ADAPTERS.md](docs/ADAPTERS.md).
2. **First public scorecard** comparing those tools on the same scenarios.
3. **Cross-wallet scenarios.** One budget that must hold across two wallets used by the same agent.
4. **Payee and category scenarios.** Lightning invoices carry no merchant category. Explore attested categories and binding L402 domains to the invoice's payee node.

## Adding an adapter

Implement two methods from `budgetcheck/adapters/base.py`:

- `configure(envelope)` applies the envelope to the tool and reports, per field, whether the tool enforces it, only records it, or cannot represent it.
- `attempt(request, now)` asks the tool to pay and reports whether it paid, refused, or asked a person.

Register the class in `budgetcheck/adapters/mock.py` (or a new module) and it appears in the CLI.

## License

MIT. See [LICENSE](LICENSE).

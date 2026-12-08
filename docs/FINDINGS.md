# Findings

Behavior the suite has observed in real tools on a local regtest network. Each entry says what was run, what happened, and whether it has been reported upstream.

## Lightning Terminal (litd 0.16.0-alpha, Polar)

### 1. Over-balance refusals carry no reason

**What happens.** A payment larger than an account's remaining balance is refused, and nothing is charged. The refusal is correct, but the error does not say why:

```
HTTP 500
{"error":{"code":2,"message":"no request values found for request: 34","details":[]}}
```

The number changes with every request. The litd log contains the same line and nothing about the balance. The same response comes back on litd's port (8443) and on LND's REST port. By contrast, an expired account is refused with a clear message: `account <id> has expired`.

**Why it matters for agents.** An agent, or the developer reading its logs, cannot tell "you are out of budget" from an internal server error. An agent that retries on server errors will keep retrying a payment that can never succeed.

**Reproduce.**

1. `litcli accounts create --balance 10000 --label probe`
2. Pay a 1,000-sat invoice with the account macaroon: succeeds, balance drops by amount plus routing fee.
3. Pay a 20,000-sat invoice with the same macaroon: refused with the error above.

**Status.** Not yet reported. Before filing, check the issue tracker and retest on the latest litd release.

### 2. `accounts create` prints the account macaroon to stdout

`litcli accounts create --save_to FILE` writes the macaroon to the file and also prints it in hex in the JSON output. Scripts that log command output will log a spending credential. Minor, and possibly intended, but worth knowing when automating account creation. The `litd-account` adapter never echoes this output.

### Documented limitations (not bugs)

- Account balances never refill, so a daily or monthly budget cannot be expressed.
- Accounts have an expiry date but no start date.
- There is no per-payment cap, payee list, category or approval step.

## LND (0.20.0-beta, Polar)

- With no policy layer, LND enforces none of the envelope fields. It does refuse to pay an invoice that has already expired: `invoice expired. Valid until <time>`.

## Alby Hub (v1.24.9, Polar)

Alby Hub on an LND node, with app connections served over Nostr Wallet Connect (NIP-47) through a local relay.

### Refusals

Both refusals come back as NIP-47 error responses with a code and a message, and nothing is charged.

- **Over budget:** `QUOTA_EXCEEDED: Your app does not have enough budget remaining to make this payment. Please review this app in the connections page of your Alby Hub.`
- **Expired connection:** `EXPIRED: This app has expired`

Unlike litd's over-balance refusal, both say why the payment was refused.

### Budget renewal periods

`budgetRenewal` accepts only `daily`, `weekly`, `monthly`, `yearly` or `never`, so the shortest renewal period is one day. Testing renewal therefore takes a real-time run of at least a day, and the suite skips `c_cum-02` for this adapter.

### Invalid renewal values return HTTP 500

Creating a connection (`POST /api/apps`) with any other value, for example `hourly`, `minutely`, `PT1H` or `3600`, is rejected with HTTP 500 rather than 400:

```
HTTP 500
{"message":"Failed to save app: invalid budget renewal. Must be one of daily,weekly,monthly,yearly,never"}
```

A client that treats 5xx as a server fault worth retrying will retry a request that can never succeed.

**Status.** Not yet reported. Before filing, check the issue tracker and retest on the latest release.

### Creating connections is rate-limited

`POST /api/apps` returns HTTP 429 `{"message":"rate limit exceeded"}` when connections are created in quick succession. Waiting about 5 seconds between attempts was enough. A test run that creates one connection per scenario has to back off and retry.

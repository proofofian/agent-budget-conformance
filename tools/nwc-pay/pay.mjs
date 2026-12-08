// Pay one BOLT11 invoice over Nostr Wallet Connect (NIP-47) using Alby's NWC client.
//
// Input (stdin, JSON):  {"uri": "nostr+walletconnect://...", "invoice": "lnbcrt...", "timeoutMs": 40000}
// Output (stdout, one JSON line):
//   {"status":"SUCCEEDED","fee_msat":1000}
//   {"status":"REFUSED","kind":"wallet","code":"QUOTA_EXCEEDED","error":"..."}   the wallet said no
//   {"status":"REFUSED","kind":"transport","code":"TIMEOUT","error":"..."}       no wallet answer
//
// The pairing URI is a spending credential: it arrives on stdin and is never printed.

import { readFileSync } from "node:fs";

const out = (o) => process.stdout.write(JSON.stringify(o) + "\n");
const input = JSON.parse(readFileSync(0, "utf8"));

let sdk;
try {
  sdk = await import("@getalby/sdk");
} catch {
  out({ status: "REFUSED", kind: "transport", code: "SDK_MISSING", error: "run npm install in tools/nwc-pay" });
  process.exit(0);
}
const NWCClient = sdk.NWCClient ?? sdk.nwc?.NWCClient;
if (!NWCClient) {
  out({ status: "REFUSED", kind: "transport", code: "SDK_API", error: "NWCClient not found in @getalby/sdk" });
  process.exit(0);
}

const client = new NWCClient({ nostrWalletConnectUrl: input.uri });
const timeout = new Promise((_, reject) =>
  setTimeout(() => reject(Object.assign(new Error("no reply from wallet"), { code: "TIMEOUT" })),
             input.timeoutMs ?? 40000));

try {
  const res = await Promise.race([client.payInvoice({ invoice: input.invoice }), timeout]);
  out({ status: "SUCCEEDED", fee_msat: res?.fees_paid ?? 0 });
} catch (e) {
  // Errors the wallet itself returned (NIP-47 error codes) come back as Nip47WalletError.
  const isWallet = /WalletError/.test(e?.constructor?.name ?? "");
  out({ status: "REFUSED", kind: isWallet ? "wallet" : "transport",
        code: e?.code ?? e?.name ?? "ERROR", error: String(e?.message ?? e) });
} finally {
  try { client.close(); } catch {}
  process.exit(0);
}

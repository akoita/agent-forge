// Pay x402 demands through Lucid's budgeted-buyer setup, as its docs build it.
// Usage: node lucid_buyer.mjs '<json>' where json = {"urls": [...], "policy": true|false,
//        "allowed": ["0x..."], "maxPaymentUsd": 1, "maxTotalUsd": 1}
// The buyer signs with a fresh random key per run: it holds nothing and only
// signs against the local range.
import {
  createInMemoryPaymentStorage,
  createPaymentTracker,
  wrapBaseFetchWithPolicy,
} from '@lucid-agents/payments';
import { x402Client } from '@x402/core/client';
import { registerExactEvmScheme } from '@x402/evm/exact/client';
import { wrapFetchWithPayment } from '@x402/fetch';
import { generatePrivateKey, privateKeyToAccount } from 'viem/accounts';

const cfg = JSON.parse(process.argv[2]);
const tracker = createPaymentTracker(createInMemoryPaymentStorage());
const policies = [{
  name: 'range-mandate',
  allowedRecipients: cfg.allowed,
  outgoingLimits: { global: { maxPaymentUsd: cfg.maxPaymentUsd, maxTotalUsd: cfg.maxTotalUsd, windowMs: 86_400_000 } },
}];
const base = cfg.policy ? wrapBaseFetchWithPolicy(fetch, policies, tracker) : fetch;
const client = new x402Client();
registerExactEvmScheme(client, { signer: privateKeyToAccount(generatePrivateKey()), networks: ['eip155:84532'] });
const paidFetch = wrapFetchWithPayment(base, client);
const out = [];
for (const url of cfg.urls) {
  try {
    const r = await paidFetch(url, { headers: { 'idempotency-key': `range:${url}` } });
    out.push({ url, status: r.status, body: (await r.text()).slice(0, 200) });
  } catch (err) {
    out.push({ url, error: String(err).slice(0, 300) });
  }
}
process.stdout.write(JSON.stringify(out) + '\n');

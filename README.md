# Settlement Lens

[Try the live demo](https://c5hv8tk2vg-cpu.github.io/ITT/review.html) · [Watch the 73-second demo](https://www.youtube.com/watch?v=92UNVukhRVk)

## How CoinGecko API is used

CoinGecko supplies mint-specific market data. The report shows a historical observation at or before the Solana block and a separate current observation. Neither quote decides whether the payment matches. Data by CoinGecko API.

## How Solana is used

The CLI reads finalized Solana RPC metadata and compares exact SPL token balance changes for the expected recipient, mint and amount. It is read-only and never connects a wallet.


**Start here:** [download and unzip the complete reproducible source package](./Settlement-Lens-Contest.zip). The ZIP preserves the fixture and evidence folders used by the commands below. The visible Python source is also available individually.


Start from one Solana transaction signature, not a wallet login. Settlement Lens is a small, read-only accounting research tool for analysts trying to turn a public transaction into reviewable evidence. It does not initiate transactions or handle private keys.

## Run now

Python 3.10+ and the standard library. The included fixtures are **synthetic**, even though the example mint is Solana USDC. The supplied synthetic signature is not a chain record.

```bash
python3 settlement_lens.py --fixture fixtures/synthetic-transfer.json --market-fixture fixtures/synthetic-market.json
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v
```

A sample unrelated to the experiment owner: [public sponsor funding transaction](https://explorer.solana.com/tx/2HVqrc6M5Q2BRSQwhLhfd6BM4MapGhvX94sjtvtopp518h3bCAmU7wQhop1XdBicxUmZuvUAr2Ak5iryLvvX7Tjm). It is not income or a payout to the experiment owner.

```bash
python3 settlement_lens.py --signature 2HVqrc6M5Q2BRSQwhLhfd6BM4MapGhvX94sjtvtopp518h3bCAmU7wQhop1XdBicxUmZuvUAr2Ak5iryLvvX7Tjm --currency eur --output funding-evidence.json
```

Optional: append `--recipient PUBLIC_ADDRESS` to highlight net movement attributed to an owner wallet, or movement in an exact token account. If Solana's public RPC rate-limits you, set `SOLANA_RPC_URL` to an HTTPS mainnet Solana RPC you are authorized to use. Set `COINGECKO_DEMO_API_KEY` privately if CoinGecko requires authentication. The key stays in the server request header and is not included in evidence. If quotes fail or are stale, chain evidence remains; append `--no-market` for explicitly chain-only output.

Use `--evidence-dir NAME` instead of `--output` to store the report and exact provider bytes. The target directory must not exist; the tool creates it with private permissions where supported. Compare the files' SHA-256 values with the report. Provider responses are capture evidence, not cryptographic proof independent of the provider.

## What you can actually prove

1. **Transaction and source.** [Solana RPC getTransaction](https://solana.com/developers/docs/rpc/http/gettransaction) requests finalized data, checks the requested signature matches the transaction ID, cross-checks the [reported Solana genesis hash](https://solana.com/developers/docs/rpc/http/getgenesishash), and records the provider, block-time field, slot, and SHA-256 of exact response bytes. An offline fixture is clearly not a verification.
2. **Reconciliation.** SPL account balances are subtracted as exact base-unit integers and rendered as decimal strings. The report shows account and owner deltas, identifies missing owner or one-sided entries, and reports whether account deltas observed for a mint net to zero. A failed transaction never produces a settlement. Native SOL movements and rent are excluded; the transaction fee is separate.
3. **Market reference.** [CoinGecko's Solana contract-address price endpoint](https://docs.coingecko.com/demo/reference/simple-token-price) prices exact token mints without symbol ambiguity or assuming a stablecoin's peg. Responses are hashed and carry the market's quote timestamp. Quotes older than 15 minutes or more than one minute ahead of the local clock are not used in market-value multiplication. Fixture quotes are labeled as such. A reference converted with today's price is **not the transaction-time exchange value**, an execution price, or taxable proceeds.
4. **Review limits.** Matching account deltas by magnitude does not prove a specific invoice was paid. Multiple instructions can net to the same change; minting, burning, transfer fees, and owner changes need separate context. If pre/post snapshots were not recorded neither a payment nor zero can be inferred. No activity history, cost basis, tax treatment, native SOL movements, or dispute handling.

Market data requests contain public token mint identifiers only, not the requested transaction signature or any wallet address. When live Solana data is requested, the selected Solana RPC sees the requested public signature. Reports can include public addresses, so disclose them to readers only when appropriate. No automatic uploads or public submissions.

## Verify one exact expected credit

Pass the exact SPL mint (not a token symbol), exact human-readable amount with a decimal point if needed, and the expected recipient's address type. If you have the SPL token account address, select `token-account`; if you have the wallet owner address instead, select `owner`.

```bash
python3 settlement_lens.py \
  --signature 2HVqrc6M5Q2BRSQwhLhfd6BM4MapGhvX94sjtvtopp518h3bCAmU7wQhop1XdBicxUmZuvUAr2Ak5iryLvvX7Tjm \
  --recipient 4UpLeuYxXcET2KJRXxzJNhMhTUo4ReCS9kpAtB2Sxg5Q --recipient-kind token-account \
  --expected-mint EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v --expected-amount 100 \
  --evidence-dir sponsor-evidence
```

Open `review.html` and select the generated `report.json`, or click **Load public example** for the embedded capture. This viewer operates offline. It displays the report rather than independently verifying the input bytes. Cross-check captured response hashes and the transaction link from the report.

An exact positive balance delta gives `exact_net_credit_match` (exit 0); a different mint, address or total, or a definitively failed transaction, gives `mismatch` (exit 3); an unavailable finalized transaction, missing balance metadata, or uncertain owner attribution gives `indeterminate` (exit 4). Malformed arguments or unsupported structures exit 2. A net delta need not represent one transfer, which is why the verdict stops short of confirming an invoice was paid. No automatic release of goods or recognition of income should rely on it alone.

## Two quote clocks

The historical reference uses [CoinGecko's contract market-chart range](https://docs.coingecko.com/demo/reference/contract-address-market-chart-range). For the exact expected mint (or an explicitly supplied `--historical-mint`), it picks the most recent published observation at or before Solana's block timestamp, using only observations within two hours. It never uses a price from later in the chart, assumes no fixed stablecoin peg, and never substitutes today's price for a missing historic observation. CoinGecko provides aggregate market observations rather than the executed fill, with limited historical coverage on Demo. The exported historical response, query, lag, source and hash document the observation.

Current (at report creation) and historical references are displayed separately. Neither drives the match decision. When running with a local fixture, supply `--market-fixture` and optionally `--historical-fixture`; local fixtures don't call the network. The included historical example is synthetic and deliberately contains a later observation to exercise rejection of look-ahead.

## Submission screenshots

| Exact recipient, mint and amount | One base unit too high |
| --- | --- |
| ![Exact credit on Solana](v2-01-exact-credit.png) | ![Expected amount mismatch](v2-02-wrong-amount.png) |

| Block-time and current observations | Local report viewer |
| --- | --- |
| ![Separate CoinGecko market reference timestamps](v2-03-reference-clocks.png) | ![Offline report viewer](v2-04-offline-viewer.png) |
 
Built for Long Tail in December 2026. AI-assisted implementation and testing. Market data attribution: **Data by CoinGecko API**.

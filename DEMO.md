# Evidence walkthrough

1. Open `review.html` and click **Load public example**. It shows an unrelated [public sponsor-funding transaction](https://explorer.solana.com/tx/2HVqrc6M5Q2BRSQwhLhfd6BM4MapGhvX94sjtvtopp518h3bCAmU7wQhop1XdBicxUmZuvUAr2Ak5iryLvvX7Tjm), not income to the experiment owner.
2. Solana's finalized RPC reported success at slot **476689484**, block time **2026-12-02T19:40:48+00:00**. The expected recipient's exact SPL token account credited **100.000000 USDC**. The other observed account decreased by the same amount. The expected SPL mint and exact net amount match, not necessarily an invoice or payment purpose.
3. Two reference clocks are separated. CoinGecko's latest eligible historical tick was **2026-12-02T19:00:00+00:00**, **2448.000 seconds before the block**, at **$0.9994919420326692 / USDC**. CoinGecko's separate current reference was **$0.9991283864643676 / USDC** at **2026-12-04T10:39:21+00:00**. Neither is the realized execution price.
4. Open `public-demo-v2/wrong-amount-report.json` in the viewer: the same public transaction **fails** an expected 100.000001 USDC. The matching amount is not rounded.
5. The four exact provider responses are in `public-demo-v2/`; hashes are in `report.json`. Replay the CLI command from the README or use included synthetic fixtures without a network.

No chain writes, wallets or private keys are required.

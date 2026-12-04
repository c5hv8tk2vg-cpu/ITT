#!/usr/bin/env python3
"""Read-only SPL settlement evidence. Python 3.10+ standard library only."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib import error, parse, request

DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
MAINNET_GENESIS = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"
MARKET = "https://api.coingecko.com/api/v3/simple/token_price/solana"
HISTORY = "https://api.coingecko.com/api/v3/coins/solana/contract/{mint}/market_chart/range"
ARRAYS = ("preTokenBalances", "postTokenBalances")
CODEC = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
MAX_SIZE = 8 * 1024 * 1024
MAX_AGE = 15 * 60
MAX_HISTORICAL_GAP = 2 * 60 * 60


class LensError(ValueError):
    pass


class IncompleteEvidence(LensError):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def b58(value, size):
    if not isinstance(value, str) or not 1 <= len(value) <= (88 if size == 64 else 44):
        return False
    n = 0
    for ch in value:
        if ch not in CODEC:
            return False
        n = n * 58 + CODEC.index(ch)
    return ((n.bit_length() + 7) // 8 + len(value) - len(value.lstrip("1"))) == size


def json_packet(packet):
    if len(packet) > MAX_SIZE:
        raise LensError("JSON exceeds the 8 MiB limit")
    try:
        v = json.loads(packet, parse_float=Decimal)
    except (ValueError, UnicodeDecodeError) as exc:
        raise LensError("Invalid JSON response") from exc
    if not isinstance(v, dict):
        raise LensError("Expected a JSON object")
    return v


def file_packet(path):
    with open(path, "rb") as f:
        return f.read(MAX_SIZE + 1)


def network(url, payload=None, headers=None):
    if parse.urlsplit(url).scheme != "https":
        raise LensError("The data provider must use HTTPS")
    body = json.dumps(payload).encode() if payload is not None else None
    h = {"Accept": "application/json", "User-Agent": "SettlementLens/0.1"}
    h.update(headers or {})
    if body is not None:
        h["Content-Type"] = "application/json"
    req = request.Request(url, body, h)
    try:
        with request.build_opener(NoRedirect()).open(req, timeout=16) as res:
            return res.read(MAX_SIZE + 1)
    except error.HTTPError as exc:
        raise LensError(f"Data provider HTTP {exc.code}") from exc
    except (error.URLError, TimeoutError) as exc:
        raise LensError("Data provider connection failed") from exc


def timestamp(n):
    if type(n) is not int:
        return None
    try:
        return datetime.fromtimestamp(n, timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OSError, OverflowError):
        return None


def token_amount(raw, decimals):
    sign = "-" if raw < 0 else ""
    digits = str(abs(raw)).zfill(decimals + 1)
    return sign + (digits if not decimals else digits[:-decimals] + "." + digits[-decimals:])


def indexed(records):
    output = {}
    for item in records:
        i, mint = item["accountIndex"], item["mint"]
        if type(i) is not int or i < 0 or i > 255 or not b58(mint, 32):
            raise LensError("Invalid token-account index or mint")
        qty, dec = item["uiTokenAmount"]["amount"], item["uiTokenAmount"]["decimals"]
        if not isinstance(qty, str) or not re.fullmatch(r"[0-9]{1,20}", qty) or int(qty) >= 2**64:
            raise LensError("Invalid raw SPL amount")
        if type(dec) is not int or not 0 <= dec <= 255:
            raise LensError("Invalid SPL decimals")
        if (i, mint) in output:
            raise LensError("Duplicate account/mint entry in a balance snapshot")
        owner = item.get("owner")
        if owner is not None and not b58(owner, 32):
            raise LensError("Invalid owner in balance snapshot")
        output[i, mint] = (int(qty), dec, owner)
    return output


def analyze(tx, signature_hint=None):
    meta = tx.get("meta")
    if not isinstance(meta, dict) or "err" not in meta:
        raise IncompleteEvidence("Missing transaction metadata or execution status")
    try:
        message = tx["transaction"]["message"]
        keys = [k["pubkey"] if isinstance(k, dict) else k for k in message["accountKeys"]]
        signatures = tx["transaction"]["signatures"]
        sig = signatures[0]
    except (KeyError, TypeError, IndexError) as exc:
        raise LensError("Missing or unreadable account key or signature list") from exc
    if not b58(sig, 64):
        raise LensError("Missing or invalid transaction signature")
    if signature_hint and signature_hint != sig:
        raise LensError("RPC response does not contain the requested transaction signature")
    if meta["err"] is not None:
        return dict(signature=sig, block_time_utc=timestamp(tx.get("blockTime")), slot=tx.get("slot"),
                    execution="failed", fee_lamports=meta.get("fee"), deltas=[], mint_checks=[],
                    owner_deltas=[], cautions=["Transaction execution failed. This report does not count token settlement."])
    if any(not isinstance(meta.get(key), list) for key in ARRAYS):
        raise IncompleteEvidence("SPL balance metadata not available; cannot infer zero or verify settlement")
    try:
        before, after = (indexed(meta[k]) for k in ARRAYS)
    except (IndexError, KeyError, TypeError) as exc:
        raise LensError("Incomplete token balance metadata") from exc
    out, cautions = [], set()
    mint_rows = defaultdict(list)
    owner_gaps = set()
    owner_changes = set()
    totals_owner = defaultdict(int)
    decimals_by_mint = {}
    for i, mint in sorted(before.keys() | after.keys()):
        pre, post = before.get((i, mint)), after.get((i, mint))
        n1, d1, o1 = pre if pre else (0, post[1], None)
        n2, d2, o2 = post if post else (0, pre[1], None)
        if i >= len(keys) or not b58(keys[i], 32):
            raise LensError("Missing or invalid token-account key at RPC account index")
        if d1 != d2 or (mint in decimals_by_mint and d1 != decimals_by_mint[mint]):
            raise LensError("Inconsistent decimals for the same mint")
        decimals_by_mint[mint] = d1
        if n1 and o1:
            totals_owner[o1, mint] -= n1
        if n2 and o2:
            totals_owner[o2, mint] += n2
        if (n1 and not o1) or (n2 and not o2):
            owner_gaps.add(mint)
            cautions.add("Some nonzero balances lack owner metadata; owner deltas may be incomplete.")
        if pre is None or post is None:
            cautions.add("A missing balance entry on one side of an otherwise complete snapshot is treated as zero; inspect account creation or closure.")
        if o1 and o2 and o1 != o2:
            owner_changes.add(mint)
            cautions.add("Token account owner changed; ownership attribution is not evidence that a transfer occurred.")
        if n1 != n2 or (o1 and o2 and o1 != o2 and (n1 or n2)):
            out.append(dict(account_index=i, token_account=keys[i], mint=mint, decimals=d1,
                            owner_before=o1, owner_after=o2, pre_raw=str(n1), post_raw=str(n2),
                            delta_raw=str(n2-n1), delta_tokens=token_amount(n2-n1,d1),
                            snapshot=("both" if pre and post else "post_only" if post else "pre_only")))
            mint_rows[mint].append(n2-n1)
    for mint, rows in mint_rows.items():
        if sum(rows):
            cautions.add("Some mint-level account deltas do not net to zero. This can reflect minting, burning, transfer fees, or unavailable metadata; it is not automatically an accounting error.")
    return dict(signature=sig, block_time_utc=timestamp(tx.get("blockTime")), slot=tx.get("slot"),
                execution="succeeded", fee_lamports=meta.get("fee"), deltas=out,
                mint_checks=[dict(mint=m, changed_accounts=len(v),
                  net_delta_raw=str(sum(v)), net_delta_tokens=token_amount(sum(v), decimals_by_mint[m])) for m,v in sorted(mint_rows.items())],
                owner_deltas=[dict(owner=o,mint=m,net_delta_raw=str(n),net_delta_tokens=token_amount(n,decimals_by_mint[m]))
                  for (o,m),n in sorted(totals_owner.items()) if n],
                evidence_flags=dict(mints_with_missing_owners=sorted(owner_gaps), mints_with_owner_changes=sorted(owner_changes)),
                cautions=sorted(cautions))


def quotes(packet, mints, currency, now, fixture=False):
    data = json_packet(packet)
    result = {}
    for m in mints:
        entry = data.get(m)
        if not isinstance(entry, dict):
            result[m] = {"status": "not_listed_or_unavailable"}
            continue
        p = entry.get(currency)
        ts = entry.get("last_updated_at")
        updated = timestamp(ts)
        if (type(p) not in (int, Decimal) or not Decimal(p).is_finite()
                or not Decimal("1e-100") <= Decimal(p) <= Decimal("1e100") or not updated):
            result[m] = {"status": "missing_price_or_timestamp"}
            continue
        ttl = now-ts
        tag = "fixture_reference" if fixture else "fresh" if -60 <= ttl <= MAX_AGE else "stale_or_clock_skew"
        result[m] = {"status": tag, "as_of_utc": updated, "unit_price": str(p)}
    return result


def expectation(report, recipient, kind, mint, amount):
    base = dict(recipient=recipient, recipient_kind=kind, mint=mint, expected_tokens=amount,
                meaning="Evidence that the expected net SPL credit was observed; not proof of payer, purpose or invoice settlement.")

    def outcome(status, reason, action, observed=None):
        return dict(base, status=status, reason=reason, next_step=action, observed_tokens=observed)

    if report["execution"] == "unknown":
        return outcome("indeterminate", report.get("evidence_error", "Transaction metadata unavailable."),
                       "Retry with a finalized mainnet RPC or check the source transaction in an explorer.")
    if report["execution"] == "failed":
        return outcome("mismatch", "The chain reports failed execution; no token settlement is counted.",
                       "Ask for the signature of a successful finalized transaction.")
    if kind == "owner":
        flags = report.get("evidence_flags",{})
        if mint in flags.get("mints_with_missing_owners",[]):
            return outcome("indeterminate", "Owner metadata is absent for a nonzero balance of this mint.",
                           "Supply the exact recipient SPL token-account address and verify its ownership separately.")
        if mint in flags.get("mints_with_owner_changes",[]):
            return outcome("indeterminate", "An account owner changed for this mint within the transaction.",
                           "Inspect ownership changes and verify the exact recipient token account separately.")
        matches = [r for r in report["owner_deltas"] if r["owner"] == recipient and r["mint"] == mint]
        received = matches[0]["net_delta_tokens"] if matches else None
        has_other_mint_credit = any(r["owner"] == recipient and int(r["net_delta_raw"]) > 0 for r in report["owner_deltas"])
    else:
        matches = [r for r in report["deltas"] if r["token_account"] == recipient and r["mint"] == mint]
        if any(r["owner_before"] and r["owner_after"] and r["owner_before"] != r["owner_after"] for r in matches):
            return outcome("indeterminate", "The expected token account changed owner in this transaction.",
                           "Inspect ownership instructions and verify who controlled the account at settlement.")
        received = matches[0]["delta_tokens"] if matches else None
        has_other_mint_credit = any(r["token_account"] == recipient and int(r["delta_raw"]) > 0 for r in report["deltas"])
    if received is None or Decimal(received) <= 0:
        msg = "This recipient has a credit, but not of the expected mint." if has_other_mint_credit else "No positive delta for the expected recipient and mint."
        return outcome("mismatch", msg, "Check the recipient address type, exact mint, and transaction signature.",received or "0")
    exp = Decimal(amount)
    actual = Decimal(received)
    if actual != exp:
        return outcome("mismatch", "Observed net credit is " + ("below" if actual < exp else "above") + " the exact expected amount.",
                       "Review partial, excess, combined or fee-affected payments separately.",received)
    return outcome("exact_net_credit_match", "Recipient, mint and exact positive net credit match.",
                   "Independently match this transaction to the invoice and inspect instructions when payer or payment intent matters.",received)


def valid_price(p):
    return type(p) in (int, Decimal) and Decimal(p).is_finite() and Decimal("1e-100") <= Decimal(p) <= Decimal("1e100")


def historical_quote(packet, block_time):
    prices = json_packet(packet).get("prices")
    if not isinstance(prices, list):
        raise LensError("Historical response has no usable prices array")
    latest = None
    for point in prices:
        if not isinstance(point, list) or len(point) != 2:
            continue
        ms, price = point
        if type(ms) is not int or not valid_price(price):
            continue
        if not block_time*1000 - MAX_HISTORICAL_GAP*1000 <= ms <= block_time*1000:
            continue
        if latest is None or ms > latest[0]:
            latest = (ms, price)
        elif ms == latest[0] and price != latest[1]:
            raise LensError("Conflicting historical quote values at the same timestamp")
    if latest is None:
        return {"status":"no_prior_quote_within_two_hours"}
    ms, price = latest
    if not timestamp(ms//1000):
        raise LensError("Historical quote timestamp out of range")
    return dict(status="available", observation_at_utc=timestamp(ms//1000),
                age_before_transaction_seconds=str(Decimal(block_time)-Decimal(ms).scaleb(-3)), unit_price=str(price))


def market_headers():
    demo = os.environ.get("COINGECKO_DEMO_API_KEY")
    return {"x-cg-demo-api-key":demo} if demo else None


def priced(amount, price):
    with localcontext() as precision:
        precision.prec = 1000
        return str(Decimal(amount)*Decimal(price))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--signature", help="Public Solana mainnet transaction signature")
    source.add_argument("--fixture", type=Path, help="Local Solana RPC JSON response or transaction object")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-market", action="store_true", help="Reconcile without calling CoinGecko")
    mode.add_argument("--market-fixture", type=Path, help="Local CoinGecko JSON, labeled as fixture only")
    parser.add_argument("--currency", choices=["usd", "eur"], default="usd")
    parser.add_argument("--rpc", default=os.environ.get("SOLANA_RPC_URL", DEFAULT_RPC), help="HTTPS Solana mainnet RPC")
    parser.add_argument("--recipient", help="Public recipient wallet (owner) or exact token-account address")
    parser.add_argument("--recipient-kind", choices=["owner","token-account"], help="Specify the type of the recipient address, required for expectations")
    parser.add_argument("--expected-mint", help="Exact SPL mint for a recipient verification")
    parser.add_argument("--expected-amount", help="Exact positive net token credit in decimal notation")
    parser.add_argument("--historical-mint", help="Get a historical market reference for this exact mint (defaults to --expected-mint)")
    parser.add_argument("--historical-fixture", type=Path, help="Local CoinGecko range response for offline demonstrations only")
    exports = parser.add_mutually_exclusive_group()
    exports.add_argument("--output", type=Path, help="Save JSON report to a new file (never overwrite)")
    exports.add_argument("--evidence-dir", type=Path, help="Save report and exact provider responses in a new private directory")
    args = parser.parse_args()
    try:
        quote_raw=historical_raw=genesis_raw=None
        genesis=None
        verifying = args.expected_mint is not None or args.expected_amount is not None
        if verifying and not all((args.recipient,args.recipient_kind,args.expected_mint,args.expected_amount)):
            raise LensError("Verification needs --recipient, --recipient-kind, --expected-mint and --expected-amount together")
        for mint in [args.expected_mint, args.historical_mint]:
            if mint is not None and not b58(mint,32):
                raise LensError("Mint must be a valid public Solana address")
        if verifying and (not re.fullmatch(r"[0-9]{1,20}(?:[.][0-9]{1,120})?", args.expected_amount)
                          or Decimal(args.expected_amount) <= 0):
            raise LensError("Expected amount must be positive exact decimal text, not scientific notation")
        if args.signature and (args.market_fixture or args.historical_fixture):
            raise LensError("Market fixtures may only be used with a local transaction fixture")
        if args.historical_fixture and not (args.historical_mint or args.expected_mint):
            raise LensError("Historical market fixture requires a mint")
        if args.historical_fixture and args.no_market:
            raise LensError("Historical market fixture and --no-market conflict")
        if args.evidence_dir and args.evidence_dir.exists():
            raise LensError("Evidence directory already exists; choose a fresh name")
        if args.recipient and not b58(args.recipient,32):
            raise LensError("Recipient must be a valid public Solana address")
        raw=None
        tx={}
        error_message=None
        try:
            if args.signature:
                if not b58(args.signature,64):
                    raise LensError("Invalid Solana mainnet signature")
                try:
                    raw = network(args.rpc, dict(jsonrpc="2.0",id=1,method="getTransaction",params=[
                        args.signature,{"commitment":"finalized","encoding":"jsonParsed","maxSupportedTransactionVersion":0}]))
                except LensError as exc:
                    raise IncompleteEvidence(str(exc)) from exc
            else:
                raw = file_packet(args.fixture)
            data = json_packet(raw)
            tx = data.get("result") if "result" in data else data
            if "error" in data or not isinstance(tx,dict):
                raise IncompleteEvidence("Transaction unavailable or RPC returned a JSON-RPC error")
            if args.signature and (data.get("id") != 1 or data.get("jsonrpc") != "2.0" or "result" not in data):
                raise IncompleteEvidence("Unexpected JSON-RPC response envelope")
            if args.signature:
                try:
                    genesis_raw=network(args.rpc,dict(jsonrpc="2.0",id=2,method="getGenesisHash",params=[]))
                    g=json_packet(genesis_raw)
                    if g.get("id") != 2 or g.get("jsonrpc") != "2.0" or g.get("result") != MAINNET_GENESIS:
                        raise LensError("RPC did not report the expected Solana mainnet genesis hash")
                    genesis=g["result"]
                except LensError as exc:
                    raise IncompleteEvidence(str(exc)) from exc
            report = analyze(tx,args.signature)
        except IncompleteEvidence as exc:
            if not verifying:
                raise
            error_message=str(exc)
            report=dict(signature=args.signature,slot=None,block_time_utc=None,fee_lamports=None,
                        execution="unknown",deltas=[],owner_deltas=[],mint_checks=[],cautions=[],evidence_error=error_message)
        report["schema"] = "settlement-lens/2"
        report["solana"] = dict(source="rpc_getTransaction" if args.signature else "local_fixture_not_verified",
          provider=parse.urlsplit(args.rpc).hostname if args.signature else None, commitment_requested="finalized" if args.signature else None,
          transaction_url="https://explorer.solana.com/tx/"+args.signature if args.signature else None,
          response_sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None,
          mainnet_genesis_observed=genesis, genesis_response_sha256=hashlib.sha256(genesis_raw).hexdigest() if genesis_raw is not None else None)
        if verifying:
            report["verification"]=expectation(report,args.recipient,args.recipient_kind,args.expected_mint,args.expected_amount)
            report["verification"]["evidence_scope"]=report["solana"]["source"]
        if args.recipient:
            report["recipient"] = dict(address=args.recipient,
                 matching_owner_deltas=[r for r in report["owner_deltas"] if r["owner"] == args.recipient],
                 matching_token_account_deltas=[r for r in report["deltas"] if r["token_account"] == args.recipient])
        block_time = tx.get("blockTime") if isinstance(tx,dict) and not error_message else None
        historical_mint = args.historical_mint or args.expected_mint
        mints = sorted({r["mint"] for r in report["deltas"]})
        market = {"provider": "CoinGecko", "endpoint": MARKET, "currency":args.currency.upper(),
                  "basis":"current_market_reference_not_transaction_time", "quotes":{}}
        report["market_reference"] = market
        if not args.no_market and mints:
            try:
                now=int(time.time())
                if args.market_fixture:
                    quote_raw=file_packet(args.market_fixture)
                elif args.fixture:
                    raise LensError("No current quote fixture supplied; the offline path never calls the network")
                else:
                    if len(mints)>100:
                        raise LensError("At most 100 unique mints per market request")
                    query=parse.urlencode(dict(contract_addresses=",".join(mints),vs_currencies=args.currency,include_last_updated_at="true",precision="full"))
                    quote_raw=network(MARKET+"?"+query,headers=market_headers())
                    now=int(time.time())
                market["retrieved_at_utc"] = timestamp(now)
                market["response_sha256"] = hashlib.sha256(quote_raw).hexdigest()
                market["source"] = "local_fixture_not_verified" if args.market_fixture else "coingecko_response"
                market["quotes"] = quotes(quote_raw,mints,args.currency,now,bool(args.market_fixture))
                market["status"] = "reference_available" if any(q["status"] in ("fresh","fixture_reference") for q in market["quotes"].values()) else "no_usable_reference"
                for r in report["deltas"]:
                    q = market["quotes"][r["mint"]]
                    if q["status"] in ("fresh","fixture_reference"):
                        r["at_reference_price"] = priced(r["delta_tokens"],q["unit_price"])
            except (LensError,OSError) as exc:
                market["status"] = "unavailable"
                market["note"] = str(exc) + ". If CoinGecko requires authentication, supply COINGECKO_DEMO_API_KEY; Solana balance evidence remains available."
        else:
            market["status"] = "disabled" if args.no_market else "no_balance_changes_to_quote"
        history=dict(provider="CoinGecko", mint=historical_mint, currency=args.currency.upper(),
                     basis="most_recent_reported_price_at_or_before_block_time_not_execution_price")
        report["transaction_time_reference"]=history
        if args.no_market:
            history["status"]="disabled"
        elif not historical_mint:
            history["status"]="mint_not_requested"
        elif type(block_time) is not int or report["execution"] != "succeeded":
            history["status"]="no_successful_transaction_with_block_time"
        elif historical_mint not in mints:
            history["status"]="no_observed_balance_change_for_mint"
        else:
            history["endpoint"]=HISTORY.format(mint=historical_mint)
            history["query"]={"vs_currency":args.currency,"from":block_time-6*3600,"to":block_time+1}
            try:
                if args.historical_fixture:
                    historical_raw=file_packet(args.historical_fixture)
                elif args.fixture:
                    raise LensError("No historical quote fixture supplied; the offline path never calls the network")
                else:
                    historical_raw=network(history["endpoint"]+"?"+parse.urlencode(history["query"]),headers=market_headers())
                history["source"]="local_fixture_not_verified" if args.historical_fixture else "coingecko_response"
                history["retrieved_at_utc"]=timestamp(int(time.time()))
                history["response_sha256"]=hashlib.sha256(historical_raw).hexdigest()
                history.update(historical_quote(historical_raw,block_time))
                if history["status"]=="available":
                    for r in report["deltas"]:
                        if r["mint"]==historical_mint:
                            r["at_historical_reference_price"]=priced(r["delta_tokens"],history["unit_price"])
            except (LensError,OSError) as exc:
                history["status"]="unavailable"
                history["note"]=str(exc)
        report["cautions"].extend([
            "A net balance change is not a trace of individual transfers; composition, purpose, payer identity, and invoice matching require separate evidence.",
            "Only SPL token-balance deltas are reconciled. Native SOL movements and rent are excluded; the transaction fee is separate.",
            "Neither market reference is an executed exchange price, realized amount, tax or accounting advice.",
            "RPC data and reported genesis identify a provider's observations; the tool does not verify Solana consensus independently.",
        ])
        result=json.dumps(report,indent=2,ensure_ascii=False)+"\n"
        if args.evidence_dir:
            args.evidence_dir.mkdir(mode=0o700)
            if raw is not None:
                (args.evidence_dir/"solana-response.json").write_bytes(raw)
            if genesis_raw is not None:
                (args.evidence_dir/"solana-genesis-response.json").write_bytes(genesis_raw)
            if quote_raw is not None:
                (args.evidence_dir/"market-response.json").write_bytes(quote_raw)
            if historical_raw is not None:
                (args.evidence_dir/"historical-market-response.json").write_bytes(historical_raw)
            (args.evidence_dir/"report.json").write_text(result,encoding="utf-8")
        elif args.output:
            with args.output.open("x",encoding="utf-8") as f:
                f.write(result)
        else:
            print(result,end="")
        if verifying:
            return {"exact_net_credit_match":0,"mismatch":3,"indeterminate":4}[report["verification"]["status"]]
        return 0
    except (LensError,OSError,TypeError) as exc:
        print("Settlement Lens:",exc,file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

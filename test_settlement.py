import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import settlement_lens as lens

HERE=Path(__file__).parent
RPC=(HERE/'fixtures/synthetic-transfer.json').read_bytes()
COINS=(HERE/'fixtures/synthetic-market.json').read_bytes()
GENESIS=json.dumps({"jsonrpc":"2.0","id":2,"result":lens.MAINNET_GENESIS}).encode()
MINT='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
SIG='1'*64

class Tests(unittest.TestCase):
    def setUp(self):
        self.tx=json.loads(RPC)['result']

    def test_exact_balance_evidence(self):
        r=lens.analyze(self.tx)
        self.assertEqual([x['delta_tokens'] for x in r['deltas']], ['-250.000000','250.000000'])
        self.assertEqual(r['mint_checks'][0]['net_delta_raw'],'0')

    def test_missing_snapshots_not_zero(self):
        self.tx['meta']['postTokenBalances']=None
        with self.assertRaisesRegex(lens.LensError,'cannot infer zero'):
            lens.analyze(self.tx)

    def test_missing_entry_treated_as_zero(self):
        self.tx['meta']['preTokenBalances'].pop()
        r=lens.analyze(self.tx)
        self.assertEqual(r['deltas'][1]['snapshot'],'post_only')
        self.assertTrue(any('creation or closure' in x for x in r['cautions']))

    def test_failed_never_settles(self):
        self.tx['meta']['err']={'InstructionError':[0,'Custom']}
        r=lens.analyze(self.tx)
        self.assertEqual(r['execution'],'failed')
        self.assertEqual(r['deltas'],[])
        self.assertEqual(r['fee_lamports'],5000)

    def test_unbalanced_not_labeled_payment(self):
        self.tx['meta']['postTokenBalances'][1]['uiTokenAmount']['amount']='249000000'
        r=lens.analyze(self.tx)
        self.assertEqual(r['mint_checks'][0]['net_delta_tokens'],'-1.000000')
        self.assertTrue(any('not automatically' in x for x in r['cautions']))

    def test_owner_change_preserved(self):
        b=self.tx['meta']['postTokenBalances'][0]
        b['owner']=self.tx['meta']['preTokenBalances'][1]['owner']
        r=lens.analyze(self.tx)
        self.assertTrue(any('owner changed' in x for x in r['cautions']))

    def test_signature_mismatch(self):
        with self.assertRaisesRegex(lens.LensError,'requested'):
            lens.analyze(self.tx,'mismatch')

    def test_amount_exact_integer(self):
        self.assertEqual(lens.token_amount(2**64-1,9),'18446744073.709551615')

    def test_stale_reference_flagged(self):
        self.assertEqual(lens.quotes(COINS,[MINT],'usd',1796389999)[MINT]['status'],'stale_or_clock_skew')
        self.assertEqual(lens.quotes(COINS,[MINT],'usd',1796380670)[MINT]['status'],'fresh')

    def test_documented_request_calls_and_no_quote_on_failure(self):
        calls=[]
        def net(url,payload=None,headers=None):
            calls.append((url,payload,headers))
            if payload:
                return GENESIS if payload["method"]=="getGenesisHash" else RPC
            raise lens.LensError('Data provider HTTP 401')
        cmd=['settlement_lens.py','--signature',SIG]
        with patch.object(lens,'network',net),patch.object(sys,'argv',cmd):
            with patch('sys.stdout',new_callable=__import__('io').StringIO) as stdout:
                self.assertEqual(lens.main(),0)
                data=json.loads(stdout.getvalue())
        self.assertEqual(calls[0][1]['method'],'getTransaction')
        self.assertEqual(calls[0][1]['params'][1]['commitment'],'finalized')
        self.assertEqual(calls[1][1]['method'],'getGenesisHash')
        self.assertTrue(calls[2][0].startswith(lens.MARKET+'?'))
        self.assertEqual(data['market_reference']['status'],'unavailable')
        self.assertNotIn('at_reference_price',data['deltas'][0])

    def test_cli_export_and_recipient(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/'evidence.json'
            p=subprocess.run([sys.executable,str(HERE/'settlement_lens.py'),
               '--fixture',str(HERE/'fixtures/synthetic-transfer.json'),
               '--market-fixture',str(HERE/'fixtures/synthetic-market.json'),
               '--recipient','So11111111111111111111111111111111111111112','--output',str(out)],
               text=True,capture_output=True)
            self.assertEqual(p.returncode,0,p.stderr)
            data=json.loads(out.read_text())
            self.assertEqual(data['solana']['response_sha256'],hashlib.sha256(RPC).hexdigest())
            self.assertEqual(data['solana']['source'],'local_fixture_not_verified')
            self.assertEqual(data['market_reference']['quotes'][MINT]['status'],'fixture_reference')
            self.assertEqual(data['recipient']['matching_owner_deltas'][0]['net_delta_tokens'],'250.000000')
            self.assertEqual(data['deltas'][1]['at_reference_price'],'249.8250000000')

    def test_historical_prior_only(self):
        h=(HERE/'fixtures/synthetic-historical.json').read_bytes()
        a=lens.historical_quote(h,1796380000)
        self.assertEqual(a["unit_price"],"0.9988")
        self.assertEqual(a["age_before_transaction_seconds"],"400.000")
        self.assertEqual(lens.historical_quote(h,1796369999)["status"],"no_prior_quote_within_two_hours")

    def test_payment_expectation_independent_cases(self):
        report=lens.analyze(self.tx)
        receiver='So11111111111111111111111111111111111111112'
        token='TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
        wrong_mint='So11111111111111111111111111111111111111112'
        self.assertEqual(lens.expectation(report,receiver,'owner',MINT,'250.000000')['status'],'exact_net_credit_match')
        self.assertEqual(lens.expectation(report,token,'token-account',MINT,'250')['status'],'exact_net_credit_match')
        for recipient,kind,mint,amount in [
            (receiver,'owner',MINT,'250.000001'),(receiver,'owner',MINT,'249.999999'),
            (receiver,'owner',wrong_mint,'250'),(receiver,'token-account',MINT,'250'),
            (token,'owner',MINT,'250'),(token,'token-account',wrong_mint,'250'),
            ('11111111111111111111111111111111','owner',MINT,'250')
        ]:
            with self.subTest(recipient=recipient,kind=kind,mint=mint,amount=amount):
                self.assertEqual(lens.expectation(report,recipient,kind,mint,amount)['status'],'mismatch')

    def test_uncertain_owner_does_not_match(self):
        self.tx["meta"]["postTokenBalances"][0].pop("owner")
        r=lens.analyze(self.tx)
        verdict=lens.expectation(r,'So11111111111111111111111111111111111111112','owner',MINT,'250')
        self.assertEqual(verdict['status'],'indeterminate')
        exact=lens.expectation(r,'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA','token-account',MINT,'250')
        self.assertEqual(exact['status'],'exact_net_credit_match')

    def test_wrong_cluster_prevents_observation(self):
        cmd=['settlement_lens.py','--signature',SIG,'--recipient','So11111111111111111111111111111111111111112',
             '--recipient-kind','owner','--expected-mint',MINT,'--expected-amount','250','--no-market']
        def net(url,payload=None,headers=None):
            return json.dumps({"jsonrpc":"2.0","id":2,"result":"unrelated-devnet-genesis"}).encode() if payload["method"]=="getGenesisHash" else RPC
        with patch.object(lens,'network',net),patch.object(sys,'argv',cmd):
            with patch('sys.stdout',new_callable=__import__('io').StringIO) as stdout:
                self.assertEqual(lens.main(),4)
                data=json.loads(stdout.getvalue())
        self.assertEqual(data["verification"]["status"],"indeterminate")
        self.assertIn("genesis",data["verification"]["reason"])

    def test_cli_exit_codes_and_offline_historical(self):
        with tempfile.TemporaryDirectory() as d:
            raw=Path(d)/'no-snapshots.json'
            broken=copy.deepcopy(self.tx);broken['meta']['postTokenBalances']=None
            raw.write_text(json.dumps(broken))
            base=[sys.executable,str(HERE/'settlement_lens.py'),'--recipient','So11111111111111111111111111111111111111112',
             '--recipient-kind','owner','--expected-mint',MINT]
            for f,amount,code,verdict in [
              (HERE/'fixtures/synthetic-transfer.json','250',0,'exact_net_credit_match'),
              (HERE/'fixtures/synthetic-transfer.json','250.000001',3,'mismatch'),
              (raw,'250',4,'indeterminate'),
            ]:
                p=subprocess.run(base+['--fixture',str(f),'--expected-amount',amount,'--no-market'],capture_output=True,text=True)
                self.assertEqual(p.returncode,code,p.stderr)
                self.assertEqual(json.loads(p.stdout)['verification']['status'],verdict)
            p=subprocess.run(base+['--fixture',str(HERE/'fixtures/synthetic-transfer.json'),'--expected-amount','250',
                        '--historical-fixture',str(HERE/'fixtures/synthetic-historical.json')],capture_output=True,text=True)
            data=json.loads(p.stdout)
            self.assertEqual(p.returncode,0,p.stderr)
            self.assertEqual(data["transaction_time_reference"]["unit_price"],"0.9988")
            self.assertEqual(data["transaction_time_reference"]["source"],"local_fixture_not_verified")
            self.assertEqual(data["market_reference"]["status"],"unavailable")

if __name__=='__main__':
    unittest.main()

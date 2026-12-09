"""Offline library identity, scaling and maturity regression checks."""
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('v3', ROOT/'hunter-reports/ai_dispatch_v3.py')
v3 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v3)

class AuditMergeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = json.loads((ROOT/'hunter-reports/experience-library-v3-20261209.json').read_text())
        cls.old = json.loads((ROOT/'hunter-reports/experience-library-v2-20261209.json').read_text())

    def test_identity_and_base_features(self):
        self.assertEqual(len(self.lib['segments']),591)
        self.assertEqual(self.lib['features'],v3.BASE)
        for new, old in zip(self.lib['segments'],self.old['segments']):
            for k in ('source','start_time','end_time'):
                self.assertEqual(new[k],old[k])
            self.assertEqual(new['allfeats'],{k:old['fingerprint'][k] for k in v3.BASE})

    def test_frontend_exact_library(self):
        self.assertEqual(self.lib,json.loads((ROOT/'frontend-app/src/Strategy/dispatch/data/experience.json').read_text()))

    def test_all_rebuilt_labels_from_csv_v3_raw_units(self):
        rebuilt=[]
        for source,loader,path in [('main_M5_H1',v3.load_main_h1,v3.v1.DATA_MAIN),('long_H1',v3.load_clean_h1,v3.v1.DATA_LONG)]:
            ts,bars,audit=loader(path)
            if source=='long_H1':
                self.assertEqual(len(bars),11462)
                self.assertEqual(audit['rejected'],1)
            rebuilt.extend(v3.build_segments(v3.v1.Market(ts,bars),source))
        for actual, expected in zip(self.lib['segments'],rebuilt):
            for name,value in actual['pnl'].items():
                self.assertEqual(value,expected['pnl'][name])

    def test_future_prices_cannot_change_closed_segment_label(self):
        class Market:
            bars=[[100,101,99,100],[100,102,99,101],[101,102,100,102],[999,1000,998,999]]
            atr=[10]*4
        pnl,trades=v3.segment_run(Market(),[1]*4,0,3)
        self.assertAlmostEqual(pnl,3.04)  # (102-100)*2 - .96, no report halving
        self.assertEqual(trades,1)
        Market.bars[-1]=[1,1,1,1]
        self.assertEqual(v3.segment_run(Market(),[1]*4,0,3),(pnl,trades))

if __name__=='__main__':
    unittest.main()

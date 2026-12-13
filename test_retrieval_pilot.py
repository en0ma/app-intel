import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
import sqlite3
from retrieval_pilot import Target,choose_sample,apply_limit,run

class RetrievalPilot(unittest.TestCase):
    def test_balanced_sample(self):
        from research_config import COUNTRIES
        tasks=[Target(c,str(i),i%50,'blocked') for c in COUNTRIES for i in range(100)]
        sample=choose_sample(tasks)
        self.assertEqual(len(sample),100)
        self.assertEqual(len(set((t.country,t.app) for t in sample)),100)
        self.assertEqual(set(t.country for t in sample),set(COUNTRIES))
        self.assertEqual(sample,choose_sample(list(reversed(tasks))))
    def test_retry_after(self):
        state={}
        apply_limit(state,'web',429,'7200',100)
        self.assertEqual(state['limits']['web']['until'],7300)
        apply_limit(state,'web',403,None,200)
        self.assertTrue(state['limits']['web']['denied'])
    def test_stops_source_globally_and_preserves_novel_ids(self):
        targets=[Target('us','1',2,'blocked'),Target('gb','1',0,'blocked'),Target('de','1',0,'blocked')]
        calls=[]; now=[100.0]
        def fetch(url,source):
            calls.append(source)
            if source=='web': raise HTTPError(url,429,'limited',{'Retry-After':'7200'},None)
            return {'feed':{'entry':[{'id':{'label':'old'},'im:rating':{'label':'5'},'content':{'label':'old'}},{'id':{'label':'new'},'im:rating':{'label':'4'},'content':{'label':'new'}}]}}
        def pause(seconds): now[0]+=seconds
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch('retrieval_pilot.load_baseline',return_value=(targets,[],{('us','1','old')},{('1','old')},[])):
                # The normal loader initializes this key.
                (root/'state.json').write_text('{"missing":[]}')
                report=run(root,root/'out',root/'state.json',fetcher=fetch,clock=lambda:now[0],pause=pause)
            self.assertEqual(calls.count('web'),1)
            self.assertEqual(calls.count('rss'),3)
            self.assertEqual(report['new_global_review_ids'],1)
            self.assertEqual(report['delta_review_country_records'],5)
            self.assertFalse(report['collection_complete'])
            self.assertFalse(report['automatic_scale'])
            with sqlite3.connect(root/'out/review_delta.sqlite') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM reviews').fetchone()[0],5)
    def test_cooldown_does_not_sleep(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'state.json').write_text('{"missing":[],"limits":{"rss":{"until":5000},"web":{"until":5000}}}')
            with patch('retrieval_pilot.load_baseline',return_value=([Target('us','1',0,'empty')],[],set(),set(),[])):
                report=run(root,root/'out',root/'state.json',fetcher=lambda *a:self.fail('network'),clock=lambda:100,pause=lambda *a:self.fail('sleep'))
            self.assertEqual(report['metrics']['rss']['attempted'],0)
            self.assertEqual(report['metrics']['web']['attempted'],0)
    def test_web_only_preserves_prior_delta_and_defers_until_due(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); prior=root/'prior'; prior.mkdir()
            (prior/'source_state.json').write_text('{"missing":[],"limits":{"web":{"until":5000}}}')
            with sqlite3.connect(prior/'review_delta.sqlite') as db:
                db.execute("CREATE TABLE reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id))")
                db.execute("INSERT INTO reviews VALUES('ios','1','us','old',4,'text','source')")
            with patch('retrieval_pilot.load_baseline',return_value=([Target('us','1',1,'blocked')],[],set(),set(),[])):
                (root/'state.json').write_text('{"missing":[]}')
                report=run(root,root/'out',root/'state.json',sources=('web',),prior=prior,fetcher=lambda *a:self.fail('network'),clock=lambda:100,pause=lambda *a:self.fail('sleep'))
            self.assertEqual(report['prior_delta_rows'],1)
            self.assertEqual(report['additional_review_country_records'],0)
            self.assertEqual(report['delta_review_country_records'],1)
            self.assertEqual(report['metrics']['web']['attempted'],0)
            self.assertNotIn('rss',report['metrics'])
if __name__=='__main__': unittest.main()

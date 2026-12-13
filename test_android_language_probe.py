import sqlite3,tempfile,unittest
from pathlib import Path
from urllib.error import HTTPError
from android_language_probe import choose,valid_rows,run

class AndroidLanguageProbe(unittest.TestCase):
    def fixture(self,path):
        with sqlite3.connect(path) as db:
            db.executescript("""CREATE TABLE apps(platform TEXT,id TEXT,country TEXT);
            CREATE TABLE reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id));
            INSERT INTO apps VALUES('android','a','de'),('android','b','de');
            INSERT INTO reviews VALUES('android','b','de','existing',4,'text','source');""")
    def test_sample_excludes_existing(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'db';self.fixture(p)
            with sqlite3.connect(p) as db:self.assertEqual(choose(db),[('de','a','de')])
    def test_rejects_invalid_rows(self):
        self.assertEqual(valid_rows([{'reviewId':'1','score':True,'content':'x'},{'reviewId':'2','score':4,'content':' '},{'reviewId':'3','score':3,'content':'good'}]),{'3':(3,'good')})
    def test_language_pairs_preserve_prior(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p/'base');self.fixture(p/'prior')
            now=[100.]
            def fetch(c,a,l):
                return ([{'reviewId':'new','score':4,'content':'text'}] if l=='de' else [],None)
            def pause(n):now[0]+=n
            r=run(p/'base',p/'prior',p/'out',p/'state.json',fetcher=fetch,clock=lambda:now[0],pause=pause)
            self.assertEqual(r['new_global_review_ids'],1)
            self.assertEqual(r['local_positive_english_empty'],1)
            self.assertEqual(r['prior_ios_delta_rows'],1)
            self.assertFalse(r['collection_complete'])
    def test_rate_limit_stops_both_languages(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);self.fixture(p/'base');self.fixture(p/'prior')
            calls=[]
            def fetch(*args):
                calls.append(args);raise HTTPError('https://play.google.com',429,'limited',{'Retry-After':'3600'},None)
            r=run(p/'base',p/'prior',p/'out',p/'state.json',fetcher=fetch,clock=lambda:100,pause=lambda _:self.fail('unexpected sleep'))
            self.assertEqual(len(calls),1)
            self.assertEqual(r['attempted'],1)
            self.assertEqual(r['complete_pairs'],0)
if __name__=='__main__':unittest.main()

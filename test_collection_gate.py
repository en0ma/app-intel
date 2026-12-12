import sqlite3
from pathlib import Path
import tempfile
import unittest
from research_config import COUNTRIES, PLATFORMS, TERMS, scope_id
from verify_collection import audit, reopen
from run_shard import BASELINE_RUN, BRANCH, candidates
from merge import merge


def fixture(path: Path, country: str, platform: str, complete: bool = True) -> None:
    path.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE apps(platform TEXT,id TEXT,country TEXT,name TEXT,rating REAL,rating_count INTEGER,installs TEXT,source TEXT,observed TEXT,PRIMARY KEY(platform,id,country));
        CREATE TABLE reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,stars INTEGER,body TEXT,source TEXT,PRIMARY KEY(platform,app_id,country,id));
        CREATE TABLE errors(stage TEXT,context TEXT,message TEXT);
        CREATE TABLE checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context));
        CREATE TABLE task_status(scope TEXT,context TEXT,status TEXT,detail TEXT,PRIMARY KEY(scope,context));
        CREATE TABLE review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor));''')
        db.executemany('INSERT INTO checkpoints VALUES(?,?,?)',[(scope_id(),platform+' search',country+':'+term) for term in TERMS.split(',')])
        db.execute('INSERT INTO apps VALUES(?,?,?,?,?,?,?,?,?)',(platform,'app',country,'fixture',4,50,None,'fixture','now'))
        n=50 if complete else 0
        db.executemany('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',[(platform,'app',country,str(i),4,'fixture','fixture') for i in range(n)])


class CollectionGate(unittest.TestCase):
    def test_rejects_unsupported_exhaustion_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'research.sqlite'; fixture(path,'us','ios')
            with sqlite3.connect(path) as db:
                for app,body,cursor,rejected in [('clean','text','',0),('zero',None,'',0),('bad','text','',1),('web','text','web:0',0)]:
                    ctx=f'ios:{app}:us'
                    db.execute('INSERT INTO apps VALUES(?,?,?,?,?,?,?,?,?)',('ios',app,'us',app,None,None,None,'fixture','now'))
                    if body: db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',('ios',app,'us','1',4,body,'fixture'))
                    db.execute('INSERT INTO task_status VALUES(?,?,?,?)',(scope_id(),ctx,'EXHAUSTED','fixture'))
                    db.execute('INSERT INTO checkpoints VALUES(?,?,?)',(scope_id(),'reviews',ctx))
                    db.execute('INSERT INTO review_pages VALUES(?,?,?,?,?,?)',(scope_id(),ctx,cursor,None,rejected,1))
                db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',('ios','zero','us','invalid',4,None,'fixture'))
                keys=db.execute('SELECT * FROM reviews ORDER BY app_id,id').fetchall()
                before=audit(db,'us','ios')
                self.assertEqual((before['target_met'],before['source_terminal_reported'],before['unresolved'],before['invalid_reviews']),(1,1,3,1))
                self.assertEqual(reopen(db,before),3)
                self.assertEqual(db.execute('SELECT * FROM reviews ORDER BY app_id,id').fetchall(),keys)
                self.assertEqual(db.execute('SELECT count(*) FROM review_page_archive').fetchone()[0],3)
                self.assertEqual(reopen(db,audit(db,'us','ios')),0)
                self.assertEqual(db.execute("SELECT count(*) FROM checkpoints WHERE stage='reviews'").fetchone()[0],1)
    def test_missing_search_and_orphan_are_not_success(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'research.sqlite'; fixture(path,'us','android')
            with sqlite3.connect(path) as db:
                self.assertTrue(audit(db,'us','android')['complete'])
                db.execute("DELETE FROM checkpoints WHERE context='us:productivity'")
                self.assertFalse(audit(db,'us','android')['complete'])
                db.execute('DELETE FROM apps')
                with self.assertRaisesRegex(ValueError,'no application'): audit(db,'us','android')
    def test_full_matrix_and_partial_gate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); shards=root/'shards'
            for c in COUNTRIES:
                for p in PLATFORMS:
                    fixture(shards/f'recovery-{c}-{p}'/'research.sqlite',c,p)
            report=merge(shards,root/'complete',export=False)
            self.assertEqual((report['status'],report['applications'],report['reviews'],report['unresolved']),('complete',2,100,0))
            with sqlite3.connect(root/'complete/research.sqlite') as db:
                self.assertEqual(db.execute('SELECT count(*) FROM reviews').fetchone()[0],1200)
            p=shards/'recovery-us-ios'/'research.sqlite'
            with sqlite3.connect(p) as db: db.execute('DELETE FROM reviews')
            self.assertEqual(merge(shards,root/'partial',export=False)['status'],'partial')
            p.unlink()
            self.assertEqual(merge(shards,root/'missing',export=False)['status'],'fatal')
    def test_dynamic_artifact_selection(self):
        def artifact(run: int, branch: str=BRANCH, expired: bool=False, own: bool=True) -> dict:
            return dict(name='recovery-us-ios',expired=expired,workflow_run=dict(id=run,head_branch=branch,repository_id=1,head_repository_id=1 if own else 2))
        ids=[BASELINE_RUN,BASELINE_RUN+1,BASELINE_RUN+2,BASELINE_RUN+3,BASELINE_RUN+4]
        page=dict(artifacts=[artifact(i) for i in ids]+[artifact(BASELINE_RUN+5,'foreign'),artifact(BASELINE_RUN+6,expired=True),artifact(BASELINE_RUN+7,own=False),artifact(BASELINE_RUN+8)])
        self.assertEqual(candidates([page],'recovery-us-ios',BASELINE_RUN+8),[ids[0],*ids[-3:]])

if __name__=='__main__': unittest.main()

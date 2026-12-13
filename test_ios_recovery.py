import sqlite3
import tempfile
import unittest
from pathlib import Path
from ios_recovery import init_rate,check_rate,record_limit,prepare_positions,SourceBlocked,reserve_web,remember_missing,next_due,update_web_pace

class DurableRecovery(unittest.TestCase):
    def test_rate_limit_persists_across_connections(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            self.assertEqual(record_limit(path,'us','web',429,'7200',now=100),'WEB_RATE_DEFERRED')
            with self.assertRaises(SourceBlocked): check_rate(path,'us','web',now=200)
            check_rate(path,'us','rss',now=200)
            check_rate(path,'gb','web',now=200)
            check_rate(path,'us','web',now=7301)
    def test_denied_source_stays_denied(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            record_limit(path,'us','rss',403,now=100)
            with self.assertRaises(SourceBlocked): check_rate(path,'us','rss',now=99999999)
    def test_cursor_recovery_preserves_chain_and_completed_tasks(self):
        db=sqlite3.connect(':memory:')
        db.executescript("""CREATE TABLE recovery_migrations(scope TEXT,name TEXT,PRIMARY KEY(scope,name));
        CREATE TABLE checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context));
        CREATE TABLE review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor));""")
        db.executemany("INSERT INTO review_pages VALUES(?,?,?,?,?,?)",[
            ('s','ios:a:us','','2',0,0),('s','ios:a:us','2','WEB_SOURCE_UNAVAILABLE',0,0),
            ('s','ios:b:us','web:20','WEB_RATE_DEFERRED',0,0),
            ('s','ios:c:us','','WEB_NOT_FOUND',0,0),
            ('s','ios:d:us','','EMPTY_FEED_UNVERIFIED',0,0)])
        db.execute("INSERT INTO checkpoints VALUES('s','reviews','ios:d:us')")
        init_rate(db)
        self.assertEqual(prepare_positions(db,'s','100'),2)
        self.assertEqual(dict(db.execute('SELECT context,cursor FROM ios_resume_positions')),{'ios:a:us':'2','ios:b:us':'web:20'})
        self.assertEqual(db.execute('SELECT count(*) FROM review_pages').fetchone()[0],5)
        self.assertEqual(prepare_positions(db,'s','100'),0)
        self.assertEqual(prepare_positions(db,'s','101'),0)
    def test_retry_after_http_date(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            record_limit(path,'us','web',429,'Thu, 01 Jan 1970 03:00:00 GMT',now=100)
            with self.assertRaises(SourceBlocked): check_rate(path,'us','web',now=10000)
            check_rate(path,'us','web',now=10801)
    def test_same_run_cooldown_expiry(self):
        db=sqlite3.connect(':memory:')
        init_rate(db)
        db.executescript("""CREATE TABLE recovery_migrations(scope TEXT,name TEXT,PRIMARY KEY(scope,name));
        CREATE TABLE checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context));
        CREATE TABLE review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor));""")
        db.execute("INSERT INTO review_pages VALUES('s','ios:a:us','web:20','WEB_RATE_DEFERRED',0,0)")
        db.execute("INSERT INTO ios_source_limits VALUES('us','web',200,1,0)")
        self.assertEqual(prepare_positions(db,'s','100',now=100),0)
        self.assertEqual(next_due(db,'s','100',now=100),200)
        self.assertEqual(prepare_positions(db,'s','100',now=201),1)
        self.assertEqual(db.execute("SELECT cursor FROM ios_resume_positions").fetchone()[0],'web:20')
        self.assertEqual(prepare_positions(db,'s','100',now=202),0)
    def test_budget_and_missing_survive_connection_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            self.assertEqual(reserve_web(path,'us','r','url1',cap=2,now=100),0)
            self.assertEqual(reserve_web(path,'us','r','url2',cap=2,now=101),11)
            with self.assertRaisesRegex(SourceBlocked,'WEB_BUDGET_DEFERRED'):
                reserve_web(path,'us','r','url3',cap=2,now=200)
            remember_missing(path,'url1')
            with self.assertRaisesRegex(SourceBlocked,'WEB_NOT_FOUND'):
                reserve_web(path,'us','r2','url1',cap=2,now=300)
            self.assertEqual(reserve_web(path,'us','r2','url3',cap=2,now=300),0)
    def test_unlimited_reservations_and_persistent_pacing(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            for n in range(45):
                self.assertEqual(reserve_web(path,'us','r',str(n),now=100+n*12),0)
            self.assertEqual(reserve_web(path,'us','r2','next',now=100+44*12+1),11)
            for _ in range(10): pace=update_web_pace(path,'us',True)
            self.assertAlmostEqual(pace,10.8)
            for _ in range(150): pace=update_web_pace(path,'us',True)
            self.assertEqual(pace,5.0)
            self.assertEqual(update_web_pace(path,'us',False,limited=True),12.0)
            self.assertEqual(update_web_pace(path,'us',False,limited=True),24.0)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT spacing FROM ios_web_pacing WHERE country='us'").fetchone()[0],24.0)
    def test_legacy_budget_block_reopens_without_count_cap(self):
        db=sqlite3.connect(':memory:')
        init_rate(db)
        db.executescript("""CREATE TABLE recovery_migrations(scope TEXT,name TEXT,PRIMARY KEY(scope,name));
        CREATE TABLE checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context));
        CREATE TABLE review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor));""")
        db.execute("INSERT INTO review_pages VALUES('s','ios:a:us','web:20','WEB_BUDGET_DEFERRED',0,0)")
        db.execute("INSERT INTO ios_web_budget VALUES('us','100',30,10)")
        self.assertEqual(prepare_positions(db,'s','100',now=100),1)
        self.assertEqual(db.execute("SELECT cursor FROM ios_resume_positions").fetchone()[0],'web:20')
if __name__=='__main__': unittest.main()

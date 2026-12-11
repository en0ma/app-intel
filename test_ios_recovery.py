import sqlite3
import tempfile
import unittest
from pathlib import Path
from ios_recovery import init_rate,check_rate,record_limit,prepare_positions,SourceBlocked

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
        self.assertEqual(prepare_positions(db,'s','100'),2)
        self.assertEqual(dict(db.execute('SELECT context,cursor FROM ios_resume_positions')),{'ios:a:us':'2','ios:b:us':'web:20'})
        self.assertEqual(db.execute('SELECT count(*) FROM review_pages').fetchone()[0],5)
        self.assertEqual(prepare_positions(db,'s','100'),0)
        self.assertEqual(prepare_positions(db,'s','101'),1)
    def test_retry_after_http_date(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'db.sqlite'
            with sqlite3.connect(path) as db: init_rate(db)
            record_limit(path,'us','web',429,'Thu, 01 Jan 1970 03:00:00 GMT',now=100)
            with self.assertRaises(SourceBlocked): check_rate(path,'us','web',now=10000)
            check_rate(path,'us','web',now=10801)
if __name__=='__main__': unittest.main()

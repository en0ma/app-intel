import sqlite3
import tempfile
import unittest
from pathlib import Path
from reconcile import reconcile

def fixture(path, ids, country='us'):
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE apps(platform TEXT,id TEXT,country TEXT,PRIMARY KEY(platform,id,country));
        CREATE TABLE reviews(platform TEXT,app_id TEXT,country TEXT,id TEXT,PRIMARY KEY(platform,app_id,country,id));
        CREATE TABLE errors(stage TEXT,context TEXT,message TEXT);
        CREATE TABLE checkpoints(scope TEXT,stage TEXT,context TEXT,PRIMARY KEY(scope,stage,context));
        CREATE TABLE task_status(scope TEXT,context TEXT,status TEXT,detail TEXT,PRIMARY KEY(scope,context));
        CREATE TABLE review_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,PRIMARY KEY(scope,context,cursor));
        """)
        db.execute('INSERT INTO apps VALUES(?,?,?)',('ios','a',country))
        db.executemany('INSERT INTO reviews VALUES(?,?,?,?)',[('ios','a',country,i) for i in ids])
        db.execute("INSERT INTO checkpoints VALUES('s','ios search','us:test')")

class Recovery(unittest.TestCase):
    def test_union_and_invalid_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            old=root/'old.sqlite'; new=root/'new.sqlite'; bad=root/'bad.sqlite'; out=root/'out.sqlite'
            fixture(old,['a','b']); fixture(new,['b','c'])
            bad.write_text('invalid')
            report=reconcile([old,new,bad],out,'us','ios')
            self.assertEqual(report['base'],str(new))
            self.assertEqual(report['reviews'],3)
            self.assertFalse(report['candidates'][-1]['valid'])
    def test_foreign_database(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); path=root/'foreign.sqlite'
            fixture(path,['a'],'gb')
            with self.assertRaises(RuntimeError): reconcile([path],root/'out.sqlite','us','ios')
    def test_terminal_history(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); old=root/'old.sqlite'; new=root/'new.sqlite'; out=root/'out.sqlite'
            fixture(old,['a']); fixture(new,['b'])
            with sqlite3.connect(old) as db:
                db.execute("INSERT INTO review_pages VALUES('s','ios:a:us','',NULL,0,1)")
                db.execute("INSERT INTO task_status VALUES('s','ios:a:us','EXHAUSTED','terminal')")
            reconcile([old,new],out,'us','ios')
            with sqlite3.connect(out) as db:
                self.assertEqual(db.execute("SELECT status FROM task_status").fetchone()[0],'EXHAUSTED')
                self.assertEqual(db.execute("SELECT count(*) FROM checkpoints WHERE stage='reviews'").fetchone()[0],1)
if __name__=='__main__': unittest.main()

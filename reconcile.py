"""Recover a coherent checkpoint snapshot and union data from valid older snapshots."""
import argparse
import json
import os
import re
import sqlite3
from pathlib import Path

def inspect(path,country,platform):
    if not path.is_file(): raise ValueError('missing database')
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        integrity=db.execute('PRAGMA integrity_check').fetchall()
        if integrity!=[('ok',)]: raise ValueError('integrity_check: '+str(integrity[:3]))
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'apps','reviews','errors','checkpoints'}<=tables: raise ValueError('missing required tables')
        apps=db.execute('SELECT count(*) FROM apps WHERE country=? AND platform=?',(country,platform)).fetchone()[0]
        reviews=db.execute('SELECT count(*) FROM reviews WHERE country=? AND platform=?',(country,platform)).fetchone()[0]
        checkpoints=db.execute('SELECT count(*) FROM checkpoints').fetchone()[0]
        if not apps: raise ValueError('zero matching apps')
        if db.execute('SELECT count(*) FROM apps WHERE country!=? OR platform!=?',(country,platform)).fetchone()[0]: raise ValueError('foreign app records')
        if db.execute('SELECT count(*) FROM reviews WHERE country!=? OR platform!=?',(country,platform)).fetchone()[0]: raise ValueError('foreign review records')
        return dict(apps=apps,reviews=reviews,checkpoints=checkpoints,integrity='ok')

def reconcile(paths,out,country,platform):
    valid=[]; report=[]
    for path in map(Path,paths):
        try:
            info=inspect(path,country,platform)
            report.append(dict(path=str(path),valid=True,**info)); valid.append(path)
        except (ValueError,sqlite3.Error,OSError) as e:
            report.append(dict(path=str(path),valid=False,error=str(e)))
        print('RECOVERY candidate',json.dumps(report[-1]),flush=True)
    if not valid: raise RuntimeError('No valid matching recovery database')
    # Keep cursor chains and task states together in the newest valid artifact.
    # A cache is an additional source, not permission to replace a newer artifact.
    base=valid[-1]
    out=Path(out); out.parent.mkdir(parents=True,exist_ok=True)
    temp=out.with_suffix('.reconciled.tmp')
    if temp.exists(): temp.unlink()
    try:
        with sqlite3.connect(base.resolve().as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(temp) as dest:
            source.backup(dest)
        with sqlite3.connect(temp) as db:
            db.execute('CREATE INDEX IF NOT EXISTS recovery_error_key ON errors(stage,context,message)')
            db.commit()
            for path in valid[:-1]:
                db.execute('ATTACH DATABASE ? AS prior',(str(path.resolve()),))
                try:
                    for table in ('apps','reviews'):
                        db.execute('INSERT OR IGNORE INTO '+table+' SELECT * FROM prior.'+table)
                    db.execute("INSERT OR IGNORE INTO checkpoints SELECT * FROM prior.checkpoints WHERE stage!='reviews'")
                    db.execute("INSERT INTO errors SELECT DISTINCT p.* FROM prior.errors p WHERE NOT EXISTS (SELECT 1 FROM errors e WHERE e.stage IS p.stage AND e.context IS p.context AND e.message IS p.message)")
                    # Never splice cursor histories across snapshots. Import coherent
                    # terminal evidence only when the destination has no history for it.
                    tables={r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
                    old={r[0] for r in db.execute("SELECT name FROM prior.sqlite_master WHERE type='table'")}
                    if {'review_pages','task_status'}<=tables and {'review_pages','task_status'}<=old:
                        terminal=db.execute("SELECT DISTINCT p.scope,p.context FROM prior.review_pages p JOIN prior.task_status s ON s.scope=p.scope AND s.context=p.context WHERE p.terminal=1 AND s.status IN ('EXHAUSTED','EXHAUSTED_WITH_REJECTIONS') AND NOT EXISTS (SELECT 1 FROM main.review_pages q WHERE q.scope=p.scope AND q.context=p.context)").fetchall()
                        for scope,ctx in terminal:
                            db.execute('INSERT OR IGNORE INTO review_pages SELECT * FROM prior.review_pages WHERE scope=? AND context=? ORDER BY rowid',(scope,ctx))
                            db.execute('INSERT OR REPLACE INTO task_status SELECT * FROM prior.task_status WHERE scope=? AND context=?',(scope,ctx))
                            db.execute("INSERT OR IGNORE INTO checkpoints VALUES(?,'reviews',?)",(scope,ctx))
                    db.commit()
                finally: db.execute('DETACH DATABASE prior')
        final=inspect(temp,country,platform)
        temp.replace(out)
    finally:
        if temp.exists(): temp.unlink()
    result=dict(base=str(base),candidates=report,**final)
    print('RECOVERY reconciled',json.dumps(result),flush=True)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--country',required=True); p.add_argument('--platform',required=True)
    p.add_argument('--out',default='results/research.sqlite')
    p.add_argument('paths',nargs='+')
    a=p.parse_args()
    # Source run IDs provide an explicit order. A final artifact wins ties with its cache.
    run_ids={'29':48670760052,'34':48730028322,'37':48747113386,'42':48790312547}
    match=re.search(r'checkpoint-v11-[a-z]+-(?:ios|android)-(\d+)-',os.getenv('RECOVERY_CACHE_KEY',''))
    cache_id=int(match.group(1)) if match else 0
    def source_order(path):
        name=Path(path).parent.name
        return (cache_id,0) if name=='cache' else (run_ids.get(name,0),1)
    report=reconcile(sorted(a.paths,key=source_order),a.out,a.country,a.platform)
    Path(a.out).with_name('recovery_report.json').write_text(json.dumps(report,indent=2))

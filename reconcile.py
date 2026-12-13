"""Recover a coherent checkpoint snapshot and union data from valid older snapshots."""
import argparse
import json
import os
import re
import sqlite3
import shutil
import tempfile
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
        foreign_apps=db.execute('SELECT count(*) FROM apps WHERE country IS NOT ? OR platform IS NOT ?',(country,platform)).fetchone()[0]
        foreign_reviews=db.execute('SELECT count(*) FROM reviews WHERE country IS NOT ? OR platform IS NOT ?',(country,platform)).fetchone()[0]
        return dict(apps=apps,reviews=reviews,checkpoints=checkpoints,integrity='ok',foreign_apps=foreign_apps,foreign_reviews=foreign_reviews)

def repair_index_copy(path, destination):
    """Only attempt index repair, never modify the original snapshot."""
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        problems=[r[0] for r in db.execute('PRAGMA integrity_check')]
    if not problems or not all(re.fullmatch(r'(?:wrong # of entries in index \S+|row \d+ missing from index \S+)',p) for p in problems):
        raise ValueError('not a supported index-only integrity failure')
    shutil.copy2(path,destination)
    with sqlite3.connect(destination) as db:
        db.execute('REINDEX')
        db.commit()
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
            raise ValueError('index repair did not restore integrity')
    return destination

def reconcile(paths,out,country,platform):
    with tempfile.TemporaryDirectory(prefix='recovery-index-') as folder:
        return _reconcile(paths,out,country,platform,Path(folder))

def _reconcile(paths,out,country,platform,repair_dir):
    valid=[]; report=[]
    for path in map(Path,paths):
        try:
            candidate=path
            repaired=False
            try:
                info=inspect(candidate,country,platform)
            except ValueError as exc:
                if not str(exc).startswith('integrity_check:'): raise
                candidate=repair_index_copy(path,repair_dir/(str(len(report))+'.sqlite'))
                info=inspect(candidate,country,platform)
                repaired=True
            report.append(dict(path=str(path),valid=True,index_repaired=repaired,**info)); valid.append((path,candidate))
        except (ValueError,sqlite3.Error,OSError) as e:
            report.append(dict(path=str(path),valid=False,error=str(e)))
        print('RECOVERY candidate',json.dumps(report[-1]),flush=True)
    if not valid: raise RuntimeError('No valid matching recovery database')
    # Keep cursor chains and task states together in the newest valid artifact.
    # A cache is an additional source, not permission to replace a newer artifact.
    base,base_file=valid[-1]
    out=Path(out); out.parent.mkdir(parents=True,exist_ok=True)
    temp=out.with_suffix('.reconciled.tmp')
    if temp.exists(): temp.unlink()
    try:
        with sqlite3.connect(base_file.resolve().as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(temp) as dest:
            source.backup(dest)
        with sqlite3.connect(temp) as db:
            db.execute('CREATE INDEX IF NOT EXISTS recovery_error_key ON errors(stage,context,message)')
            db.commit()
            for original,path in valid[:-1]:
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
        # Output only the requested shard; originals remain untouched.
        with sqlite3.connect(temp) as db:
            db.execute('DELETE FROM reviews WHERE country IS NOT ? OR platform IS NOT ?',(country,platform))
            db.execute('DELETE FROM apps WHERE country IS NOT ? OR platform IS NOT ?',(country,platform))
            db.execute("CREATE TEMP TABLE selected_contexts AS SELECT platform||':'||id||':'||country AS context FROM apps")
            db.execute("DELETE FROM checkpoints WHERE (stage='reviews' AND context NOT IN (SELECT context FROM selected_contexts)) OR (stage!='reviews' AND (stage!=? OR substr(context,1,?)!=?))",(platform+' search',len(country)+1,country+':'))
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ('review_pages','ios_page_signatures','ios_resume_positions','ios_retired_pages'):
                if table in tables:
                    db.execute('DELETE FROM '+table+' WHERE context NOT IN (SELECT context FROM selected_contexts)')
            if 'task_status' in tables:
                db.execute("DELETE FROM task_status WHERE context NOT IN (SELECT context FROM selected_contexts) AND substr(context,1,?)!=?",(len(country)+1,country+':'))
            db.commit()
        final=inspect(temp,country,platform)
        if final['foreign_apps'] or final['foreign_reviews']: raise ValueError('shard isolation failed')
        # Confirm no application or review key from any valid input was lost.
        with sqlite3.connect(temp) as db:
            for _,path in valid:
                db.execute('ATTACH DATABASE ? AS source_check',(str(path.resolve()),))
                try:
                    for table,columns in (('apps','platform,id,country'),('reviews','platform,app_id,country,id')):
                        missing=db.execute(f'SELECT count(*) FROM (SELECT {columns} FROM source_check.{table} WHERE country=? AND platform=? EXCEPT SELECT {columns} FROM main.{table})',(country,platform)).fetchone()[0]
                        if missing: raise ValueError(f'Recovery lost {missing} {table} keys')
                finally: db.execute('DETACH DATABASE source_check')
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
    run_ids={'29':48670760052,'34':48730028322,'37':48747113386,'42':48790312547,'52':48803585236,'57':48809998688,'58':48827396164,'59':48866498009,'60':48879634979}
    match=re.search(r'checkpoint-v11-[a-z]+-(?:ios|android)-(\d+)-',os.getenv('RECOVERY_CACHE_KEY',''))
    cache_id=int(match.group(1)) if match else 0
    def source_order(path):
        name=Path(path).parent.name
        return (cache_id,0) if name=='cache' else (run_ids.get(name,0),1)
    report=reconcile(sorted(a.paths,key=source_order),a.out,a.country,a.platform)
    Path(a.out).with_name('recovery_report.json').write_text(json.dumps(report,indent=2))

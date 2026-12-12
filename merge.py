"""Merge original observations once; derive unique views and verify coverage."""
import csv
import json
import os
from pathlib import Path
import sqlite3
from typing import Any
from research_config import COUNTRIES, PLATFORMS, VALID_REVIEW
from verify_collection import read_audit


def merge(shards: Path, out: Path, export: bool = True) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    expected = {(c,p) for c in COUNTRIES for p in PLATFORMS}
    reports: list[dict[str, Any]] = []
    errors: list[str] = []
    valid: list[Path] = []
    for c,p in sorted(expected):
        path = shards/f'recovery-{c}-{p}'/'research.sqlite'
        try:
            reports.append(read_audit(path,c,p))
            valid.append(path)
        except (ValueError, OSError, sqlite3.Error) as exc:
            errors.append(f'{c}/{p}: {exc}')
    result = dict(status='fatal' if errors else 'partial' if any(not r['complete'] for r in reports) else 'complete',
                  missing_or_invalid_shards=errors, reports=reports)
    if not valid:
        (out/'coverage.json').write_text(json.dumps(result,indent=2))
        raise ValueError('No validated shards')
    db_path = out/'research.sqlite'
    if db_path.exists():
        raise ValueError('Refusing to overwrite existing evidence database')
    with sqlite3.connect(db_path) as db:
        for path in valid:
            db.execute('ATTACH DATABASE ? AS shard',(str(path.resolve()),))
            for table in ('apps','reviews','errors'):
                schema = db.execute('SELECT sql FROM shard.sqlite_master WHERE name=?',(table,)).fetchone()[0]
                if 'IF NOT EXISTS' not in schema:
                    schema = schema.replace('CREATE TABLE','CREATE TABLE IF NOT EXISTS',1)
                db.execute(schema)
                db.execute(f'INSERT INTO {table} SELECT * FROM shard.{table}')
            db.commit()
            db.execute('DETACH DATABASE shard')
        db.execute('CREATE INDEX review_country_key ON reviews(platform,app_id,id,country)')
        db.execute('''CREATE VIEW unique_apps AS SELECT * FROM apps a WHERE country=(SELECT min(b.country)
            FROM apps b WHERE (b.platform,b.id)=(a.platform,a.id))''')
        # Keep all observations. Prefer a valid written record when IDs overlap.
        db.execute(f'''CREATE VIEW unique_reviews AS SELECT platform,app_id,id,stars,body,source,country FROM
            (SELECT r.*,row_number() OVER (PARTITION BY platform,app_id,id ORDER BY
            CASE WHEN {VALID_REVIEW} THEN 0 ELSE 1 END,country) AS rn FROM reviews r) WHERE rn=1''')
        if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
            raise ValueError('Merged database integrity check failed')
        for table,key in [('apps','applications'),('reviews','stored_reviews')]:
            if db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]!=sum(r[key] for r in reports):
                raise ValueError(f'{table} row count mismatch')
        result.update(applications=db.execute('SELECT count(*) FROM unique_apps').fetchone()[0],
                      reviews=db.execute('SELECT count(*) FROM unique_reviews').fetchone()[0],
                      unresolved=sum(r['unresolved'] for r in reports),
                      valid_observations=sum(r['valid_reviews'] for r in reports))
        if export:
            for table in ('apps','reviews','errors'):
                cursor=db.execute(f'SELECT * FROM {table}')
                with (out/f'{table}.csv').open('w',newline='') as f:
                    writer=csv.writer(f); writer.writerow([x[0] for x in cursor.description]); writer.writerows(cursor)
    (out/'coverage.json').write_text(json.dumps(result,indent=2))
    (out/'status.json').write_text(json.dumps({k:v for k,v in result.items() if k!='reports'},indent=2))
    lines=['# App Intel — collection',f"Status: {result['status']}",
           f"Unique applications: {result['applications']:,}",f"Unique review IDs: {result['reviews']:,}",
           '| Country | Platform | Target met | Source reported terminal | Unresolved | Missing searches |',
           '|---|---|---:|---:|---:|---:|']
    for r in reports:
        lines.append(f"| {r['country']} | {r['platform']} | {r['target_met']} | {r['source_terminal_reported']} | {r['unresolved']} | {len(r['missing_searches'])} |")
    lines += errors + ['Storefront is retrieval context, not verified reviewer residence. No opportunity analysis until collection gate passes.']
    report='\n'.join(lines)+'\n'
    (out/'summary.md').write_text(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f: f.write(report)
    print(report)
    return result


if __name__ == '__main__':
    result=merge(Path('shards/recovery'),Path('results'))
    if result['status']!='complete' or os.getenv('COLLECTION_JOBS_OK','true')!='true':
        raise SystemExit('Collection gate has not passed; see coverage.json')

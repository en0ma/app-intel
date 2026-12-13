"""Independent collection ledger: distinguish data, source reports and gaps."""
from collections import Counter
from pathlib import Path
import sqlite3
from typing import Any
from research_config import COUNTRIES, PLATFORMS, TERMS, REVIEW_TARGET, VALID_REVIEW, scope_id


def audit(db: sqlite3.Connection, country: str, platform: str) -> dict[str, Any]:
    if country not in COUNTRIES or platform not in PLATFORMS:
        raise ValueError('Unexpected shard identity')
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('SQLite integrity check failed')
    for table in ('apps', 'reviews'):
        if db.execute(f'SELECT count(*) FROM {table} WHERE country IS NOT ? OR platform IS NOT ?', (country, platform)).fetchone()[0]:
            raise ValueError(f'Foreign {table} in shard')
    if db.execute('''SELECT count(*) FROM reviews r WHERE NOT EXISTS
        (SELECT 1 FROM apps a WHERE (a.platform,a.id,a.country)=(r.platform,r.app_id,r.country))''').fetchone()[0]:
        raise ValueError('Review has no application')
    scope = scope_id()
    searches = {r[0] for r in db.execute('SELECT context FROM checkpoints WHERE scope=? AND stage=?', (scope, platform+' search'))}
    missing_searches = [f'{country}:{term}' for term in TERMS.split(',') if f'{country}:{term}' not in searches]
    counts = db.execute(f'''SELECT a.id, count(r.id), sum(CASE WHEN {VALID_REVIEW} THEN 1 ELSE 0 END)
        FROM apps a LEFT JOIN reviews r ON (a.platform,a.id,a.country)=(r.platform,r.app_id,r.country)
        GROUP BY a.id ORDER BY a.id''').fetchall()
    if not counts:
        raise ValueError('No applications in shard')
    statuses = dict(db.execute('SELECT context,status FROM task_status WHERE scope=?', (scope,)))
    checkpoints = {r[0] for r in db.execute("SELECT context FROM checkpoints WHERE scope=? AND stage='reviews'", (scope,))}
    terminal = {ctx:(last,bad,web) for ctx,last,bad,web in db.execute("SELECT context,max(terminal),sum(rejected),max(terminal=1 AND cursor LIKE 'web:%') FROM review_pages WHERE scope=? GROUP BY context", (scope,))}
    categories: Counter[str] = Counter()
    outstanding: list[dict[str, Any]] = []
    for app, total, valid in counts:
        ctx = f'{platform}:{app}:{country}'
        status = statuses.get(ctx, 'UNRECORDED')
        ended, rejected, web_terminal = terminal.get(ctx, (0, 0, 0))
        if valid >= REVIEW_TARGET:
            category = 'target_met'
        elif valid and ended and not rejected and not web_terminal and status == 'EXHAUSTED':
            category = 'source_terminal_reported'
        else:
            category = 'unresolved'
            reason = ('EMPTY_TERMINAL_UNVERIFIED' if ended and not valid else
                      'REJECTED_TERMINAL' if ended and rejected else
                      'WEB_TERMINAL_UNVERIFIED' if ended and web_terminal else
                      'CHECKPOINT_UNSUPPORTED' if ctx in checkpoints else status)
            outstanding.append(dict(context=ctx, valid_reviews=valid, stored_reviews=total,
                                    reason=reason, checkpoint=ctx in checkpoints))
        categories[category] += 1
    stored = sum(row[1] for row in counts)
    valid = sum(row[2] for row in counts)
    if sum(categories.values()) != len(counts) or stored != db.execute('SELECT count(*) FROM reviews').fetchone()[0]:
        raise ValueError('Coverage accounting mismatch')
    return dict(country=country, platform=platform, applications=len(counts), stored_reviews=stored,
                valid_reviews=valid, invalid_reviews=stored-valid, target_met=categories['target_met'],
                source_terminal_reported=categories['source_terminal_reported'],
                unresolved=len(outstanding), missing_searches=missing_searches,
                outstanding=outstanding, complete=not outstanding and not missing_searches,
                terminal_caveat='Stored source terminal reports, not proof of all reviews in the store.')


def reopen(db: sqlite3.Connection, report: dict[str, Any]) -> int:
    """Retain source rows and archive invalid completion evidence before reopening."""
    scope = scope_id()
    contexts = [r['context'] for r in report['outstanding'] if r['checkpoint']]
    if not contexts:
        return 0
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS review_page_archive AS
            SELECT *, '' AS archive_reason FROM review_pages WHERE 0''')
        for ctx in contexts:
            db.execute('''INSERT INTO review_page_archive SELECT *, 'unsupported completion'
                FROM review_pages WHERE scope=? AND context=? AND terminal=1''', (scope,ctx))
            db.execute('DELETE FROM review_pages WHERE scope=? AND context=? AND terminal=1', (scope,ctx))
            db.execute("DELETE FROM checkpoints WHERE scope=? AND stage='reviews' AND context=?", (scope,ctx))
            db.execute('INSERT OR REPLACE INTO task_status VALUES(?,?,?,?)', (scope,ctx,'REVALIDATION_REQUIRED','Independent audit rejected completion'))
    return len(contexts)


def read_audit(path: Path, country: str, platform: str) -> dict[str, Any]:
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True) as db:
        return audit(db, country, platform)

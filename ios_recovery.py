"""Durable Apple source cooldown and cursor recovery. Never discard valid page chains."""
import sqlite3
import time
from email.utils import parsedate_to_datetime

DEFERRED={'rss':'RSS_RATE_DEFERRED','web':'WEB_RATE_DEFERRED'}
DENIED={'rss':'RSS_ACCESS_DENIED','web':'WEB_ACCESS_DENIED'}
LEGACY_RETRY={'EMPTY_FEED_UNVERIFIED','WEB_SOURCE_UNAVAILABLE','PAGINATION_UNVERIFIED'}

class SourceBlocked(Exception):
    def __init__(self,state):
        super().__init__(state); self.state=state

def init_rate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ios_source_limits(
      country TEXT,source TEXT,until REAL,strikes INTEGER,denied INTEGER,
      PRIMARY KEY(country,source))""")
    db.commit()

def check_rate(path,country,source,now=None):
    now=time.time() if now is None else now
    with sqlite3.connect(path,timeout=30) as db:
        row=db.execute("SELECT until,denied FROM ios_source_limits WHERE country=? AND source=?",(country,source)).fetchone()
    if row and row[1]: raise SourceBlocked(DENIED[source])
    if row and row[0]>now: raise SourceBlocked(DEFERRED[source])

def record_limit(path,country,source,code,retry_after=None,now=None):
    now=time.time() if now is None else now
    if code not in (401,403,429): return
    with sqlite3.connect(path,timeout=30) as db:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute("SELECT until,strikes,denied FROM ios_source_limits WHERE country=? AND source=?",(country,source)).fetchone()
        strikes=(old[1] if old else 0)+1
        denied=int(code in (401,403) or bool(old and old[2]))
        delay=min(14400,1800*2**min(strikes-1,3))
        if retry_after:
            try: delay=max(delay,int(retry_after))
            except (ValueError,TypeError):
                try: delay=max(delay,parsedate_to_datetime(retry_after).timestamp()-now)
                except (ValueError,TypeError,OverflowError): pass
        until=max(now+delay,old[0] if old else 0)
        db.execute("INSERT OR REPLACE INTO ios_source_limits VALUES(?,?,?,?,?)",(country,source,until,strikes,denied))
    return DENIED[source] if denied else DEFERRED[source]

def prepare_positions(db,scope,run_id):
    """Retain prior chains. Persist overrides until a page is committed."""
    db.execute("""CREATE TABLE IF NOT EXISTS ios_resume_positions(
      scope TEXT,context TEXT,cursor TEXT,PRIMARY KEY(scope,context))""")
    db.execute("CREATE TABLE IF NOT EXISTS ios_retired_pages(scope TEXT,context TEXT,cursor TEXT,next_cursor TEXT,rejected INTEGER,terminal INTEGER,migration TEXT)")
    migration='ios-resume-v5'
    first=not db.execute("SELECT 1 FROM recovery_migrations WHERE scope=? AND name=?",(scope,migration)).fetchone()
    # Retry rate-deferred tasks once in a later workflow, never repeatedly in slices.
    run_marker='ios-rate-retry:'+run_id
    retry_deferred=not db.execute("SELECT 1 FROM recovery_migrations WHERE scope=? AND name=?",(scope,run_marker)).fetchone()
    allowed=(LEGACY_RETRY if first else set())|(set(DEFERRED.values()) if retry_deferred else set())
    count=0
    if allowed:
        rows=db.execute("""SELECT p.context,p.cursor,p.next_cursor FROM review_pages p
            WHERE p.scope=? AND p.context LIKE 'ios:%' AND p.terminal=0
            AND p.rowid=(SELECT max(q.rowid) FROM review_pages q WHERE q.scope=p.scope AND q.context=p.context)
            AND NOT EXISTS (SELECT 1 FROM checkpoints k WHERE k.scope=p.scope AND k.stage='reviews' AND k.context=p.context)""",(scope,)).fetchall()
        for ctx,cursor,state in rows:
            if state not in allowed: continue
            # Old web fallback rows sometimes used the RSS cursor. Retrying that
            # RSS page is safer than inventing a website offset.
            db.execute("INSERT OR IGNORE INTO ios_resume_positions VALUES(?,?,?)",(scope,ctx,cursor or ''))
            db.execute("INSERT INTO ios_retired_pages SELECT scope,context,cursor,next_cursor,rejected,terminal,? FROM review_pages WHERE scope=? AND context=? AND cursor=?",(migration,scope,ctx,cursor))
            count+=1
    db.execute("INSERT OR IGNORE INTO recovery_migrations VALUES(?,?)",(scope,migration))
    db.execute("INSERT OR IGNORE INTO recovery_migrations VALUES(?,?)",(scope,run_marker))
    db.commit()
    return count

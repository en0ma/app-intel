"""Apple RSS pagination: use explicit links, never turn a limit into a restart."""
import re
from urllib.parse import urlsplit

LIMIT = 'PAGE_LIMIT'
UNVERIFIED = 'PAGINATION_UNVERIFIED'
DUPLICATE = 'DUPLICATE_PAGE'
BLOCKED = {LIMIT, UNVERIFIED, DUPLICATE}

def link_page(href, app_id, country):
    if not isinstance(href,str): return None
    try: u=urlsplit(href)
    except ValueError: return None
    if u.scheme not in ('http','https') or u.hostname not in ('itunes.apple.com','apps.apple.com'): return None
    if u.username or u.password: return None
    parts=u.path.strip('/').split('/')
    if not parts or parts[0].lower()!=country.lower() or 'customerreviews' not in parts or 'id='+str(app_id) not in parts: return None
    pages=[re.fullmatch(r'page=(\d+)',p) for p in parts]
    pages=[int(m.group(1)) for m in pages if m]
    return pages[0] if len(pages)==1 and pages[0]>=1 else None

def pagination(feed,page,app_id,country,has_entries,limit=10):
    links=feed.get('link',[])
    if isinstance(links,dict): links=[links]
    if not isinstance(links,list): return UNVERIFIED,False
    rels={}
    for link in links:
        attrs=link.get('attributes',{}) if isinstance(link,dict) else {}
        if not isinstance(attrs,dict): continue
        rel=attrs.get('rel')
        if rel in ('self','first','last','next'):
            value=link_page(attrs.get('href'),app_id,country)
            if value is None or (rel in rels and rels[rel]!=value): return UNVERIFIED,False
            rels[rel]=value
    last=rels.get('last'); nxt=rels.get('next'); current=rels.get('self')
    if current is not None and current!=page: return UNVERIFIED,False
    if last is not None:
        if page==last and (nxt is None or nxt==page): return None,True
        if page>last or (nxt is not None and nxt>last): return UNVERIFIED,False
    if nxt is not None and nxt>page:
        return (str(nxt),False) if nxt<=limit else (LIMIT,False)
    if last is not None and page<last:
        return (str(page+1),False) if page<limit else (LIMIT,False)
    # A valid self link alone does not prove a complete feed. Do not invent exhaustion.
    return UNVERIFIED,False

def restore_cursor(rows):
    """Rows in insertion order: reject a nonterminal null cursor from legacy code."""
    if not rows: return None
    cursor, nxt, terminal=rows[-1]
    return nxt if nxt is not None or terminal else UNVERIFIED

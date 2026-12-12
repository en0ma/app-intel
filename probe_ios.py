"""Bounded Apple RSS diagnostics; never record review text or reviewer names."""
import argparse
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl, urlencode
from urllib.request import urlopen
from ios_pagination import pagination

def metadata(feed):
    links=feed.get('link',[])
    if isinstance(links,dict): links=[links]
    result=[]
    if isinstance(links,list):
        for link in links:
            attrs=link.get('attributes',{}) if isinstance(link,dict) else {}
            if not isinstance(attrs,dict): continue
            href=attrs.get('href')
            clean=None; shape=None
            if isinstance(href,str):
                try:
                    u=urlsplit(href)
                    # Capture format without following untrusted links or recording secrets.
                    shape={'scheme':u.scheme,'host':u.hostname,'relative':not bool(u.netloc),'path_length':len(u.path),'query_keys':sorted({k for k,v in parse_qsl(u.query)}),'has_fragment':bool(u.fragment)}
                    if not u.netloc and not u.scheme and u.path.startswith('/') and not u.path.startswith('//'):
                        clean=u._replace(query=urlencode([(k,v) for k,v in parse_qsl(u.query) if k.lower() in ('page','id','sortby','format','l')]),fragment='').geturl()
                    elif u.hostname in ('itunes.apple.com','apps.apple.com') and not u.username and not u.password:
                        query=urlencode([(k,v) for k,v in parse_qsl(u.query) if k.lower() in ('page','id','sortby','format','l')])
                        clean=u._replace(query=query,fragment='').geturl()
                    else: clean='[non-Apple or invalid URL]'
                except ValueError: clean='[invalid URL]'
            result.append({'rel':attrs.get('rel'),'href':clean,'url_shape':shape})
    entries=feed.get('entry')
    cards=entries if isinstance(entries,list) else [entries] if isinstance(entries,dict) else []
    return {'feed_keys':sorted(feed),'entry_type':type(entries).__name__,'entry_count':len(cards),
            'review_entries':sum(isinstance(x,dict) and 'im:rating' in x for x in cards),
            'link_type':type(feed.get('link')).__name__,'links':result}

def probe(db_path,country,limit=5):
    with sqlite3.connect(db_path) as db:
        candidates=db.execute("""SELECT a.id,count(r.id) FROM apps a LEFT JOIN reviews r
            ON r.platform=a.platform AND r.app_id=a.id AND r.country=a.country
            WHERE a.country=? AND a.platform='ios' GROUP BY a.id HAVING count(r.id)<50
            ORDER BY count(r.id),a.id""",(country,)).fetchall()
    # Sample zero-review, low-review, middle and near-target apps if available.
    indices=sorted({round(i*(len(candidates)-1)/max(1,limit-1)) for i in range(min(limit,len(candidates)))}) if candidates else []
    observations=[]
    for index in indices:
        app_id,prior_count=candidates[index]
        item={'country':country,'app_id':app_id,'stored_reviews':prior_count,'page':1}
        try:
            url=f'https://itunes.apple.com/{country}/rss/customerreviews/page=1/id={app_id}/sortby=mostrecent/json'
            with urlopen(url,timeout=15) as response:
                item['http_status']=response.status
                payload=json.load(response)
            if not isinstance(payload,dict) or not isinstance(payload.get('feed'),dict): raise ValueError('Invalid Apple feed envelope')
            feed=payload['feed']; item.update(metadata(feed))
            cursor,terminal=pagination(feed,1,app_id,country,bool(item['review_entries']))
            item.update(next_cursor=cursor,terminal=terminal)
        except Exception as exc:
            item.update(error_type=type(exc).__name__,http_status=getattr(exc,'code',None))
        observations.append(item)
        print('APPLE_FEED_PROBE',json.dumps(item),flush=True)
        time.sleep(1.5)
    return observations

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--country',required=True);p.add_argument('--db',default='results/research.sqlite')
    p.add_argument('--limit',type=int,default=5)
    args=p.parse_args()
    result=probe(args.db,args.country,max(1,min(5,args.limit)))
    Path(args.db).with_name('ios_feed_diagnostics.json').write_text(json.dumps(result,indent=2))

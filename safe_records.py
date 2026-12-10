import logging
import math

def number(value, integer=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)): return None
    if not math.isfinite(value): return None
    return int(value) if integer else float(value)

def normalize_apps(rows):
    if not isinstance(rows,list): raise ValueError('Invalid app list')
    out=[]
    for x in rows:
        if not isinstance(x,dict) or not isinstance(x.get('appId'),str) or not x['appId'].strip():
            logging.warning('Skipping malformed app card'); continue
        out.append(dict(appId=x['appId'],title=x.get('title') if isinstance(x.get('title'),str) else None,score=number(x.get('score')),ratings=number(x.get('ratings'),True),installs=x.get('installs') if isinstance(x.get('installs'),str) else None))
    if rows and not out: raise ValueError('All app cards malformed')
    return out

def normalize_reviews(rows):
    if not isinstance(rows,list): raise ValueError('Invalid review list')
    out=[]
    for x in rows:
        if not isinstance(x,dict) or not isinstance(x.get('reviewId'),str) or not x['reviewId'].strip() or not isinstance(x.get('content'),str) or type(x.get('score')) is not int or not 1<=x['score']<=5:
            logging.warning('Skipping malformed review record'); continue
        out.append(x)
    if rows and not out: raise ValueError('All review records malformed')
    return out

def install_safe_parser():
    # Optional metadata paths can be absent in Google Play payloads.
    # Only guard the library's element extraction boundary, not HTTP requests.
    try:
        from google_play_scraper.utils.element import ElementSpec
    except ImportError:
        logging.info('Scraper element adapter unavailable'); return
    original=getattr(ElementSpec,'extract_content',None)
    if not callable(original): return
    def extract(self,*args,**kwargs):
        try: return original(self,*args,**kwargs)
        except (TypeError,IndexError,KeyError,AttributeError) as exc:
            logging.warning('Missing or malformed scraper element: %s',type(exc).__name__)
            return None
    ElementSpec.extract_content=extract

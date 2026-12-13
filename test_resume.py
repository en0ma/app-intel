import os,sys,tempfile,subprocess,sqlite3
from pathlib import Path
collector=Path(__file__).with_name('collect.py').resolve()
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    (root/'google_play_scraper.py').write_text("class Sort: NEWEST=0\ndef search(*a,**k): return [{'appId':'fixture','title':'Fixture'}]\ndef reviews(*a,**k): return ([{'reviewId':'r1','score':5,'content':'fixture'}],None)\n")
    (root/'sitecustomize.py').write_text("import urllib.request,io,json\ndef fake(url,**kwargs):\n data={'results':[{'trackId':1,'trackName':'Fixture'}]} if 'search?' in url else {'feed':{'entry':[{'id':{'label':'r1'},'im:rating':{'label':'5'},'content':{'label':'fixture'}}]}}\n return io.BytesIO(json.dumps(data).encode())\nurllib.request.urlopen=fake\n")
    env=dict(os.environ,PYTHONPATH=str(root),COLLECTION_BUDGET_SECONDS='60')
    env.pop('GITHUB_STEP_SUMMARY',None)
    cmd=[sys.executable,str(collector),'--countries','us','--terms','fixture','--limit','1','--reviews','1']
    subprocess.run(cmd,cwd=root,env=env,check=True)
    with sqlite3.connect(root/'results/research.sqlite') as db:
        assert db.execute('select count(*) from checkpoints').fetchone()[0]==4
        assert db.execute('select count(*) from reviews').fetchone()[0]==2
        db.execute("delete from checkpoints where stage='reviews' and context='android:fixture:us'")
        db.execute("delete from reviews where platform='android'")
    subprocess.run(cmd,cwd=root,env=env,check=True)
    with sqlite3.connect(root/'results/research.sqlite') as db:
        assert db.execute('select count(*) from checkpoints').fetchone()[0]==4
        assert db.execute('select count(*) from reviews').fetchone()[0]==2
        assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
print('Offline checkpoint recovery test passed')

import unittest
from rss_followup import classify
from ios_sources import rss_urls

def link(rel,page):
    return {'attributes':{'rel':rel,'href':rss_urls('us','123',page)[0]}}
def page(n,last,ids):
    return {'feed':{'entry':[{'id':{'label':i},'im:rating':{'label':'4'},'content':{'label':'text'}} for i in ids],
        'link':[link('self',n),link('first',1),link('last',last),link('next',n+1)]}}
def empty():
    return {'feed':{'link':[link('self',2)]+[{'attributes':{'rel':r,'href':''}} for r in ('first','last','next','previous')]}}
class RSSFollowup(unittest.TestCase):
    def test_confirmed_source_terminal(self):
        self.assertEqual(classify(page(1,1,['a']),empty(),empty(),'123','us'),'source_terminal_reported')
    def test_single_blank_does_not_complete(self):
        self.assertEqual(classify(page(1,1,['a']),empty(),None,'123','us'),'unverified')
    def test_blank_before_advertised_end_not_terminal(self):
        self.assertEqual(classify(page(1,3,['a']),empty(),empty(),'123','us'),'unverified')
    def test_duplicate_page(self):
        self.assertEqual(classify(page(1,1,['a']),page(2,2,['a']),None,'123','us'),'duplicate_page')
    def test_additional_page(self):
        self.assertEqual(classify(page(1,1,['a']),page(2,2,['b']),None,'123','us'),'additional_page')
    def test_empty_first_page_not_terminal(self):
        self.assertEqual(classify({'feed':{}},None,None,'123','us'),'unverified')
if __name__=='__main__': unittest.main()

import json, unittest
from safe_records import parse_review_page
class Regex:
    class REVIEWS:
        @staticmethod
        def findall(dom): return [dom]
def frame(page):
    return json.dumps([[None,None,json.dumps(page)]])
class PaginationTests(unittest.TestCase):
    def test_next(self):
        self.assertEqual(parse_review_page(frame([[['id']],['cursor']]),Regex),([['id']],'cursor'))
    def test_terminal(self):
        self.assertEqual(parse_review_page(frame([[],None]),Regex),([],None))
        self.assertEqual(parse_review_page(frame([None,None]),Regex),([],None))
    def test_invalid(self):
        for page in ([[]],[[],42],[[],[]],[None,['next']],[None],[[],[None]]):
            with self.assertRaises(ValueError): parse_review_page(frame(page),Regex)
if __name__=='__main__': unittest.main()

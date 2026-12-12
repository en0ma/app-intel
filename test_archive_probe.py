import unittest,tempfile,zipfile
from pathlib import Path
from archive_probe import inspect,columns,parse_row
class ArchiveProbe(unittest.TestCase):
    def test_requires_exact_identity(self):
        self.assertIsNone(parse_row({'App':'name','Review':'text'},columns(['App','Review'])))
    def test_counts_deduplicated_historical_matches(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'data.zip'
            with zipfile.ZipFile(p,'w') as z:
                z.writestr('reviews.csv','App ID,Country,Review ID,Review,Rating,Date\n1,us,10,old,4,2025-01-01\n1,us,11,new,3,2025-01-01\n1,us,11,new,3,2025-01-01\n1,gb,12,other,3,2025-01-01\n')
            r=inspect(p,{('us','1'):49},{('us','1','10')})
            self.assertEqual(r['counts']['csv_rows'],4)
            self.assertEqual(r['counts']['potential_historical_additions'],1)
            self.assertEqual(r['counts']['already_stored'],1)
            self.assertEqual(r['historical_target_candidates'],1)
    def test_missing_country_does_not_invent_country(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'data.zip'
            with zipfile.ZipFile(p,'w') as z:
                z.writestr('reviews.csv','App ID,Review ID,Review,Rating,Date\n1,10,text,5,2025-01-01\n')
            r=inspect(p,{('us','1'):0},set())
            self.assertEqual(r['counts']['valid_exact_identity_rows'],0)
            self.assertEqual(r['matching_unresolved_tasks'],0)
if __name__=='__main__':unittest.main()

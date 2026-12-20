import unittest
from benchmark_hazard_engine import fuse_research


class ResearchFusionTests(unittest.TestCase):
    def test_conservative_union_and_unavailable_fallback(self):
        for level in ('CRITICAL','WARNING','UNKNOWN','FAULT','SAFE'):
            for geometry in ('POSSIBLE_INTERSECTION','NO_INTERSECTION_UNDER_ASSUMPTIONS','UNAVAILABLE'):
                fused,fallback,reason=fuse_research(level,geometry)
                self.assertEqual(fallback,geometry=='UNAVAILABLE')
                if level=='CRITICAL': self.assertEqual(fused,'CRITICAL')
                if geometry!='POSSIBLE_INTERSECTION': self.assertEqual(fused,level)
                elif level not in ('CRITICAL','WARNING'): self.assertEqual(fused,'WARNING')
                if level=='UNKNOWN' and geometry=='NO_INTERSECTION_UNDER_ASSUMPTIONS':
                    self.assertEqual(fused,'UNKNOWN')


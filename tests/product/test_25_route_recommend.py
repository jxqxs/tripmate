from dataclasses import replace
from datetime import timedelta
import unittest
from app.r9.demo import sample
from app.r9.recommend import recommend, Scope


class TestRouting(unittest.TestCase):
    def setUp(self):
        self.data = sample()

    def run_it(self, **overrides):
        return recommend(**{**self.data, **overrides})

    def test_reference(self):
        v = self.run_it()
        self.assertEqual(v['preference_refs'],['p1','p2'])
        self.assertEqual(v['choices'][0]['stop'],'b')
        self.assertEqual(v['choices'][0]['arrival'],'2026-10-04T19:45:00+08:00')
        self.assertEqual(v['skipped'],[['a','over_walk_limit'],['d','return_conflict']])

    def test_unrelated_scope(self):
        for scope in (Scope('qa','other'),Scope('other','trip-1')):
            v=self.run_it(retrieved=[replace(m,scope=scope) for m in self.data['retrieved']])
            self.assertEqual(v['preference_refs'],[])
            self.assertEqual(v['choices'][0]['stop'],'c')

    def test_deleted_or_stale(self):
        for versions in [{'p1':1}, {'p1':1,'p2':3}]:
            v=self.run_it(current_versions=versions)
            self.assertEqual(v['choices'][0]['stop'],'c')
            self.assertEqual(v['preference_refs'],['p1'])

    def test_current_override(self):
        v=self.run_it(query=replace(self.data['query'], current_walk_max_min=10))
        self.assertEqual(v['choices'][0]['stop'],'c')
        self.assertNotIn('p1',v['preference_refs'])

    def test_conflicting_preference(self):
        a, b = self.data['retrieved']
        v=self.run_it(retrieved=[a,b,replace(a,ref='p3',value=9)],
                      current_versions=dict(self.data['current_versions'],p3=1))
        self.assertEqual(v,{'status':'ask','slot':'walk_max_min'})

    def test_route_unverified(self):
        s=self.data['candidates'][1]
        for leg in [None,replace(s.onward,seconds=0),replace(s.onward,status='partial'),
                    replace(s.onward,observed_at=self.data['as_of']-timedelta(minutes=11)),
                    replace(s.onward,origin='another'),replace(s.onward,provider='other')]:
            self.assertEqual(self.run_it(candidates=[replace(s,onward=leg)])['status'],'need_route')

    def test_boundary_and_one_second_over(self):
        s=self.data['candidates'][1]
        s=replace(s,stay_min=60)
        self.assertEqual(self.run_it(candidates=[s])['choices'][0]['slack_seconds'],0)
        self.assertEqual(self.run_it(candidates=[replace(s,onward=replace(s.onward,seconds=481))])['status'],'no_fit')

    def test_order(self):
        self.assertEqual(self.run_it(),self.run_it(candidates=list(reversed(self.data['candidates']))))

    def test_no_overclaim(self):
        self.assertEqual(self.run_it(provider='amap')['status'],'need_route')

    def test_withdrawn(self):
        a,b=self.data['retrieved']
        result=self.run_it(retrieved=[a,replace(b,usable=False)])
        self.assertEqual(result['preference_refs'],['p1'])
        self.assertEqual(result['choices'][0]['stop'],'c')

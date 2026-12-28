"""Offline fixtures for the benchmark's exact-action selection."""
import unittest
from driver import issue_form


class IssueForms(unittest.TestCase):
    def setUp(self):
        self.parse = issue_form
        self.path = "/bench/example/issues/new"
        self.form = ('<form action="/bench/example/issues/new" method="post">'
                     '<input name="_csrf" value="outer"><input name="title">'
                     '<textarea name="content"></textarea></form>')

    def test_isolated_fields(self):
        child = '<form method="post" action="/other"><input name="_csrf" value="child"></form>'
        html = '<template>'+self.form+'</template>'+self.form.replace('<textarea',child+'<textarea')
        self.assertEqual(self.parse(html.encode(),self.path,True),(self.path,{"_csrf":"outer"}))

    def test_duplicate_and_external(self):
        for html in (self.form*2,self.form.replace(self.path,"https://other.invalid"+self.path)):
            with self.assertRaises(RuntimeError):
                self.parse(html.encode(),self.path,True)

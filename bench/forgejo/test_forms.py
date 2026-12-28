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

class Redirects(unittest.TestCase):
    def test_issue_and_comment_receipts(self):
        from driver import forgejo_redirect
        path="/bench/example/issues/2"
        forgejo_redirect(b'{"redirect":"/bench/example/issues/2"}',path)
        forgejo_redirect(b'{"redirect":"https://localhost:8443/bench/example/issues/2#issuecomment-6"}',path)

    def test_rejects_error_external_and_wrong_issue(self):
        from driver import forgejo_redirect
        for data in (b'{"error":"form"}',b'{"redirect":"//other/bench/example/issues/2"}',
                     b'{"redirect":"/bench/example/issues/21"}',b'<html>'):
            with self.assertRaises((ValueError,RuntimeError)):
                forgejo_redirect(data,"/bench/example/issues/2")

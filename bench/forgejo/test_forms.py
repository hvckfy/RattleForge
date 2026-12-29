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


class RattleForgeForms(unittest.TestCase):
    def setUp(self):
        import driver
        from unittest.mock import patch
        self.driver = driver
        flags = patch.multiple(driver, RF=True, CTX={})
        flags.start()
        self.addCleanup(flags.stop)

    def test_issue_and_comment_forms_with_other_actions(self):
        issues = self.driver.RP + "/issues"
        new = (f'<form method="post" action="{issues}?repo_id=7">'
               '<input name="title"><textarea name="body"></textarea></form>')
        self.assertEqual(issue_form(new.encode(), issues, True), (issues+"?repo_id=7", {}))
        item = issues + "/2"
        form = f'<form method="post" action="{item}?repo_id=7">'
        comment = '<textarea name="body"></textarea></form>'
        html = (form+'<input name="meta_version"><input name="labels"><input name="link"></form>'
                + form+'<input name="edit_version"><input name="title">'+comment
                + form+'<input name="version"><button name="stage" value="done"></button></form>'
                + form+comment)
        self.assertEqual(issue_form(html.encode(), item, False), (item+"?repo_id=7", {}))
        with self.assertRaises(RuntimeError):
            issue_form(html.replace("repo_id=7", "repo_id=8").encode(), item, False)


class KanbanForms(unittest.TestCase):
    """Exercise all fixture receipts with both layouts of the stage controls."""

    def setUp(self):
        import kanban_probe as probe
        self.probe = probe
        self.state = {n:"todo" for n in probe.TITLES}
        self.versions = {n:1 for n in self.state}
        self.writes = []

    def fixture(self, legacy=False, change=lambda page:page):
        from driver import Form
        probe = self.probe

        def get(method, path):
            self.assertEqual((method,path), ("GET",probe.BOARD))
            html = []
            for stage in probe.STAGES:
                html.append(f'<section class="board-column" data-stage="{stage}">')
                for n,current in self.state.items():
                    if current!=stage:
                        continue
                    item = f'{probe.ROOT}/issues/{n}?board=1&amp;before=0&amp;after=0'
                    html.append(f'<div class="card board-card"><div><a href="{item}"><b>'
                                f'{probe.TITLES[n]}</b></a></div>'
                                f'<form method="post" action="{item}&amp;repo_id=7">'
                                f'<input type="hidden" name="version" value="{self.versions[n]}">')
                    for value in probe.STAGES:
                        if legacy and value==stage:
                            continue
                        attrs = '' if legacy else (' aria-pressed="true" disabled' if value==stage
                                                   else ' aria-pressed="false"')
                        html.append(f'<button name="stage" value="{value}"{attrs}><svg></svg></button>')
                    html.append('</form></div>')
                html.append('</section>')
            return 200,change("".join(html)).encode()

        def post(path, fields):
            expected = [(4,"doing"),(5,"doing"),(6,"doing"),(7,"done"),(8,"done"),(9,"done"),
                        (1,"doing"),(1,"todo")]
            n,target = expected[len(self.writes)]
            self.assertEqual(path,f"{probe.ROOT}/issues/{n}?board=1&before=0&after=0&repo_id=7")
            self.assertEqual(fields,{"version":str(self.versions[n]),"stage":target})
            self.state[n] = target
            self.versions[n] += 1
            self.writes.append((n,target))
            return 303,b""

        evidence = probe.rattleforge(get,post,Form,7)
        self.assertEqual(len(self.writes),8)
        self.assertEqual(probe.validate_probe("rattleforge",evidence)["status"],"rf_board_contract_observed")

    def test_current_stage_is_disabled(self):
        self.fixture()

    def test_legacy_two_destinations(self):
        self.fixture(legacy=True)

    def test_rejects_mismatched_metadata_before_write(self):
        for old,new in (("repo_id=7","repo_id=8"),('name="version" value="1"','name="version" value="0"'),
                        ('aria-pressed="true" disabled','aria-pressed="true"'),
                        ('aria-pressed="true" disabled','aria-pressed="false" disabled'),
                        ('value="doing" aria-pressed="false"','value="doing" aria-pressed="false" disabled'),
                        ('value="todo" aria-pressed="true" disabled','value="done" aria-pressed="true" disabled'),
                        ('fixture-ticket-02','wrong-title')):
            with self.subTest(old=old), self.assertRaises(ValueError):
                self.fixture(change=lambda page:page.replace(old,new))
            self.assertEqual(self.writes,[])

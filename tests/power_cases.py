"""Only allowlisted, confirmed runner owners can opt into VM lifecycle management."""


def check_power(owner, member, root, runners, submit, runner):
    inventory = root / 'power.targets'
    endpoint = submit + '&power=' + runner
    form = dict(mode='form', revision=0, target='pve2/120', startup_seconds=300, idle_seconds=60, enabled='true')
    assert '/power.js' not in owner.request(runners)
    owner.request(endpoint, form, status=403)
    inventory.write_text(f'# local test inventory\n{runner} pve2 120\n{runner} pve1 123\n')
    try:
        page = owner.request(runners)
        assert '/power.js' in page and 'pve2/120' in page and 'pve1/123' in page
        assert 'name="enabled" type="checkbox" value="true" checked' not in page
        member.request(endpoint, form, status=403)
        owner.request('/runners?power=' + runner, form, status=404)
        owner.request(endpoint, dict(form, target='pve2/123'), status=403)
        owner.request(endpoint, dict(form, idle_seconds=29), status=422)
        owner.request(endpoint, form, redirect=runners)
        owner.request(endpoint, form, status=409)
        owner.request(endpoint, dict(form, revision=1, target='pve1/123'), status=409)
        page = owner.request(runners)
        assert 'name="enabled" type="checkbox" value="true" checked' in page
        source = 'provider: proxmox\r\nnode: "pve2"\r\nvmid: 120\r\nstartup_seconds: 321\r\nidle_seconds: 90\r\nenabled: false\r\n'
        spec = dict(mode='yaml', revision=1, yaml=source)
        for wrong in ('node: pve1', 'host: external', 'token: no'):
            owner.request(endpoint, dict(spec, yaml=source+wrong), multiline=True, status=400)
        owner.request(endpoint, spec, multiline=True, redirect=runners)
        page = owner.request(runners)
        assert 'value="321"' in page and 'value="90"' in page
        assert 'name="enabled" type="checkbox" value="true" checked' not in page
        inventory.write_text(f'{runner} pve2 120\n999 pve1 120')
        assert '/power.js' not in owner.request(runners)
        owner.request(endpoint, dict(form, revision=2), status=403)
    finally:
        inventory.unlink()


def power_cycle(owner, root, runners, submit, runner):
    """Run the controller on a live read-only forge database without a real VM."""
    import sqlite3
    import sys
    from contextlib import closing
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
    from test_vm_controller import FakePVE
    from vm_controller import reconcile_managed

    inventory = root / 'power.targets'
    endpoint = submit + '&power=' + runner
    form = dict(mode='form', revision=2, target='pve2/120', startup_seconds=300, idle_seconds=60)
    config, state, api = {"runner": int(runner)}, {}, FakePVE()
    db = (root / "forge.db").as_uri() + "?mode=ro"

    def tick(now):
        with closing(sqlite3.connect(db, uri=True)) as conn:
            reconcile_managed(conn, state, config, inventory, now, lambda cfg: api)

    inventory.write_text(f'{runner} pve2 120\n')
    try:
        owner.request(endpoint, dict(form, enabled="true"), redirect=runners)
        tick(0)
        assert not api.actions
        yield
        tick(10)
        tick(20)
        assert api.actions == ["start"]
        yield
        tick(400)
        assert api.actions == ["start"]
        yield
        tick(459)
        assert api.actions == ["start"]
        tick(460)
        assert api.actions == ["start", "shutdown"]
        owner.request(endpoint, dict(form, revision=3), redirect=runners)
    finally:
        inventory.unlink()

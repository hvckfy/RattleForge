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

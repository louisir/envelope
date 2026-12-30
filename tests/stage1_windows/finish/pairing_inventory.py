"""Review only public pairing schemas and boolean role observations. Output aggregates only."""
import json
import sys
from pathlib import Path

from resilience_ledger import HERE, ev, must


def fields(mapping, names):
    must(isinstance(mapping,dict) and set(mapping)==set(names.split()),'unexpected fields')


def contact(card):
    fields(card,'agreement_public display_name key_id signing_public version')


def verify(folder,record):
    trace = folder/'trace.jsonl'
    must(record['real'] and ev.sha(trace)==record['trace'],'unverified source')
    pairs = {'U-A':'U-W','V-W':'V-A'}
    pending,approved,completed,reopened = {},{},set(),set()
    for line in trace.read_text('utf8').splitlines():
        event = ev.loads(line)
        data,d = event['data'],event['role']
        if d=='command':
            if data['op']=='complete' and not data['negative']:
                must(data['approval']==approved[data['actor']],'different completion')
            continue
        if 'reply' not in data:
            continue
        reply = data['reply']
        if 'request' in reply:
            q = reply['request']
            fields(q,'challenge created_at_unix_ms device_contact device_id expires_at_unix_ms generation signature version')
            contact(q['device_contact'])
            pending[d] = q
        if 'approval' in reply:
            mate = pairs[d]
            package = reply['approval']
            fields(package,'kind version pairing_request certificate roster contacts_envelope_b64 contacts_sender_key_id')
            must(reply['primary'] is True and mate not in approved and
                 package['pairing_request']==pending[mate], 'pairing request')
            roster = package['roster']
            fields(roster,'devices expires_at_unix_ms issued_at_unix_ms revoked_device_ids root_contact roster_version signature version')
            contact(roster['root_contact'])
            must(len(roster['devices'])==2 and roster['roster_version']==2,'granted devices')
            for cert in roster['devices']:
                fields(cert,'device_contact device_id expires_at_unix_ms generation granted_at_unix_ms pairing_challenge pairing_proof root_contact signature version')
                contact(cert['device_contact'])
                must(cert['root_contact']==roster['root_contact'],'public contact')
            granted = package['certificate']
            must(granted in roster['devices'] and granted['device_contact']==pending[mate]['device_contact']
                 and granted['device_id']==pending[mate]['device_id'] and
                 package['contacts_envelope_b64'] and isinstance(package['contacts_envelope_b64'],str),
                 'granted contact')
            approved[mate] = package
        if d in approved and reply.get('bound') and d not in completed:
            must(reply['primary'] is False and reply['device']==pending[d]['device_id'] and
                 reply['account']==approved[d]['roster']['root_contact']['key_id'], 'linked role')
            completed.add(d)
        if event['case']=='reopen' and d in pairs.values():
            must(reply['primary'] is False, 'linked role after restart')
            reopened.add(d)
    must(set(pairs.values())==set(approved)==completed==reopened,'roles')
    return len(approved)


if __name__=='__main__':
    root = HERE/'review'
    runs = {k:v for name in ('joined','evening') for k,v in ev.read(root/(name+'.json'))['runs'].items()}
    extra = ev.read(root/'returning.json')
    runs[extra['run']] = extra['proof']
    must(len(runs)==12,'runs')
    checks = {k:verify(HERE/'retry'/k,v) for k,v in runs.items()}
    result = dict(count=sum(checks.values()),checks=checks,prior=ev.sha(root/'returning.json'),
                  source=ev.sha(Path(__file__)),formal_case_passed=False)
    path = root/'pairing.json'
    if '--write' in sys.argv:
        with path.open('x',encoding='utf8') as f:
            json.dump(result,f,indent=2)
    must(ev.read(path)==result,'inventory')
    print('approved and reopened',result['count'],ev.sha(path))

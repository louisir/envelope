"""Read-only independent check of a stopped, single-account NET-01 batch."""
from contextlib import closing
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from scripts import acceptance_evidence as ev
from scripts.acceptance_cases import check_delivery


def require(ok, label):
    if not ok:
        raise ValueError(label)


def only(items):
    item, = items
    return item


def verify(folder, library):
    plan = ev.read(folder/'candidate.json')
    audit = ev.read(folder/'audit.json')
    require(plan['worker']['envelope_ffi.dll'] == ev.sha(library), 'native artifact mismatch')
    native = ev.NativeVerifier(library)
    events = [ev.loads(s) for s in (folder/'trace.jsonl').read_text(encoding='utf8').splitlines()]
    retired = ev.read(folder/'retired.json')
    require(retired['pending_commands']==0 and only([r['data']['exit'] for r in events if r['role']=='host'])==0,
            'incomplete shutdown')
    require(all('error' not in r['data'] and r['data'].get('exit', 0) == 0 for r in events), 'process failure')
    require(audit['verified'] and len(plan['cases']) == len(set(plan['cases'])) and
            {r['case'] for r in events} == {'setup', *plan['cases']}, 'batch coverage')
    summary, mailbox, ids = {}, {}, set()
    for case in plan['cases']:
        evidence = ev.read(folder/(case+'-delivery.json'))
        direction=plan.get('direction','W-W')
        check_delivery('NET-01_'+direction+'_single_'+case, evidence)
        intent = ev.read(folder/(case+'-intent.json'))
        rows = [r for r in events if r['case'] == case]

        def records(role, field):
            return [r['data'] for r in rows if r['role'] == role and field in r['data']]

        staged = records('source','staged')
        expected = staged[0]['staged']
        binding = {key: expected[''.join(part.capitalize() for part in key.split('_'))]
                   for key in ('operation_id','sender_key_id','recipient_key_id','envelope_id',
                               'envelope_sha256','not_after')}
        eid = binding['envelope_id']
        require(eid not in ids and all(s == staged[0] for s in staged) and
                binding['sender_key_id'] == intent['source'] and binding['recipient_key_id'] == intent['target']
                and staged[0]['logical'] == eid and staged[0]['body'] == intent['body'], 'staging mismatch')
        ids.add(eid)
        source = only(records('source-reopen','id'))
        dest = only(records('target-reopen','id'))
        visible = only(records('target-render','offscreen'))
        sent, received = only(evidence['sent']), only(evidence['received'])
        roles = intent.get('roles',['V-W','U-W'])
        require([sent['source'], only(sent['targets'])['device']]==roles and
                sent['logical_id']==received['envelope_id']==eid and sent['body_sha256']==intent['body']
                and intent['case']==case and intent['scope']=='single', 'proof differs from intent')
        for role in ('source','target'):
            init=only(records(role,'contact'))
            require(init['empty'] and init['KeyId']==intent[role] and init['DeviceId']==intent[role+'_device'],
                    'wrong role')
        if direction.endswith('-A'):
            require(visible==only(records('target-check','offscreen')) and len(visible['rgba_sha256'])==64
                    and any(s['text']==s['visible']==s['messages']==1 and s['view']=='resumed'
                            for s in records('target-check','view')), 'missing Flutter proof')
        receipt = ev.loads(source['result'])
        contact = ev.loads(only(records('target','contact'))['contact'])
        proof = native.call(op='verify_result', result=receipt, contact=contact, binding=binding)
        require(proof['outcome']=='delivered' and int(proof['received_at']) < int(binding['not_after'])
                and receipt == ev.loads(dest['ack']) and source['binding']==expected, 'unverified delivery')
        require(source['count']==dest['count']==visible['offscreen']==visible['total']==1 and
                source['body']==dest['body']==visible['body']==intent['body'] and
                source['id']==dest['id']==visible['id']==eid and
                source['self']==dest['peer']==intent['source'] and source['peer']==dest['self']==intent['target']
                and not dest['hidden'] and source['verified'] and source['delivery']=='Delivered'
                and (direction.startswith('A-') or not source['retained']), 'unexpected row')
        wire = records('wire','via')
        trace = only(evidence['received'])['attempts']
        require(all(w['hash']==binding['envelope_sha256'] for w in wire) and
                [(w['via'], w['result']) for w in wire] ==
                [(w['via'], 'returned' if w['result']=='confirmed' else w['result']) for w in trace
                 if w['via']!='mailbox'], 'wire mismatch')
        if case in ('direct','route','ackloss'):
            ack = only(records('ack','recipient_result'))
            require(ack['recipient_result']==receipt and ack['envelope_id']==eid, 'wrong ACK')
        first = records('source','end')[0]['end']
        http=records('source','http')
        require(any(h['http'].startswith('/v2/routes/') and h['status']==200 for h in http)==(case!='direct')
                and any(h['http']=='/v2/envelopes' and h['status']==200 for h in http)==(
                    case in ('ackloss','mailbox','recovery')), 'HTTP path')
        if case == 'recovery':
            require(first == only(records('source','reopened'))['reopened'] and first['retained']
                    and first['pending']=='Pending' and not first['verified'] and not first['result']
                    and records('source','blocked'), 'restart state')
        if case in ('ackloss','mailbox','recovery'):
            sync = only(records('target','sync'))['sync']
            require(sync['Pulled']==sync['Acknowledged']==1 and sync['Quarantined']==0
                    and sync['Imported']==int(case!='ackloss') and sync['Duplicates']==int(case=='ackloss'),
                    'unexpected import or duplicate')
            stored = records('source','end')[-1]['end']
            require(not stored['verified'] and stored['storage']=='Replicated' and stored['retained']
                    and stored['binding']==expected and not stored['result'], 'early success')
            mailbox[eid] = (binding,receipt)
        summary[case] = dict(id=eid, verified=True, stored=dest['count'], offscreen=visible['offscreen'],
                             wire=[w['result'] for w in wire], mailbox=eid in mailbox)
    require(set(audit['ids'])==set(mailbox) and len(mailbox)==audit['result_guards_verified'], 'guard inventory')
    checks = {}
    for path in (folder/'private').rglob('*.sqlite3'):
        node = path.stem
        require(node not in checks,'multiple databases')
        _, db = ev.db_read(path)
        with closing(db):
            require(db.execute('PRAGMA quick_check').fetchone()[0]=='ok','sqlite')
        data = ev.collect('server',path,node,folder.name,'NET-01')
        require(data['scope']['node_id']==node and int(data['scope']['applied_index'])==audit['head']
                and data['scope']['cluster_id']==ev.read(folder/'relay.json')['config']['cluster_id'],'head')
        seen = set()
        for row in data['records']:
            key = row['binding']['envelope_id']
            require(key not in seen and mailbox[key]==(row['binding'],row['result']) and row['terminal'],'mail')
            seen.add(key)
            verified = native.call(op='verify_result',result=row['result'],contact=row['contact'],binding=row['binding'])
            require(verified['outcome']=='delivered','detached result')
        require(seen == set(mailbox),'incomplete store')
        checks[node] = dict(sha256=data['source_sha256'], quick_check='ok', delivered=len(seen),head=audit['head'])
    require(set(checks)=={'S1','S2'}, 'replicas')
    return dict(cases=summary, replicas=checks, trace_sha256=ev.sha(folder/'trace.jsonl'),
                vm_run=plan['vm_run'], formal_case_passed=False)


if __name__ == '__main__':
    print(json.dumps(verify(Path(sys.argv[1]),Path(sys.argv[2])),indent=2))

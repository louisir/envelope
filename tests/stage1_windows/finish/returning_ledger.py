"""Verify an additional GRP-09 observation against the immutable evening receipts."""
import argparse
from pathlib import Path
import csv
import hashlib
import io
import json

from evening_markers import inspect
from resilience_ledger import HERE, ev, must, previous
from returning_review import verify


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('lib',type=Path)
    parser.add_argument('number',type=int)
    parser.add_argument('--write',action='store_true')
    args = parser.parse_args()
    review,base = HERE/'review',HERE/'retry'
    _,seen = previous()
    used = set()
    def add(folder,count):
        vm = ev.read(folder/'candidate.json')['vm']
        must(vm and vm not in used,'vm reuse')
        used.add(vm)
        ids = ev.read(folder/'audit.json')['ids']
        must(len(ids)==len(set(ids))==count and seen.isdisjoint(ids),'duplicate')
        seen.update(ids)
        return hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest()
    for name,h in [('index.json','66b61dd03b5af771187f9ee1ce6305830af41adcc23f153945d101d58a214267'),
                   ('joined.json','6478e3c19ba68ff6240725163061eba5eb7016e32390453517693d7a62ffd78d'),
                   ('evening.json','90b8559f27b4c23ccc442d7da816b8189a50ed851f998a1f3747f7fc9fed3f5e'),
                   ('evening-updated.csv','8b923eed1527921658ce350e4ed6f2690e32732357b1dd96a7b0fc72d178dc83'),
                   ('known-markers.json','1a77135b6075df52afb7cc7e6a7e076f2c3f8db0aa9540a030f24c695b751a22')]:
        must(ev.sha(review/name)==h,'baseline '+name)
    for name in ev.read(review/'index.json')['real_batches']:
        add(HERE/name,24)
    for ledger in ('joined','evening'):
        for key,data in ev.read(review/(ledger+'.json'))['runs'].items():
            must(add(base/key,data['signed'])==data['ids_sha256'],'prior receipts')
    must(len(seen)==20252,'baseline size')
    folder = base/f'returning_{args.number}'
    result = verify(folder,args.lib)
    candidate,probe = (ev.read(d/'candidate.json') for d in (folder,base/'preflight2'))
    must(candidate['platforms']==probe['platforms'] and candidate['frozen']==probe['frozen'] and
         result['real'] and json.loads(json.dumps(result))==ev.read(folder/'verified.json'),'real run')
    fingerprint = add(folder,result['signed'])
    report = dict(previous=ev.sha(review/'evening.json'),run=folder.name,proof=result,
                  ids_sha256=fingerprint,markers=inspect(folder),total=len(seen),evening=len(seen)-19106,
                  formal_case_passed=False)
    with (review/'evening-updated.csv').open(encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    changes = 0
    for row in rows:
        if row['instance'].startswith('GRP-09_'):
            changes += 1
            row['追加证据'] += '。追加双向离线发件人重启前后、旧信任及同步后受众，见 returning.json'
            row['后续复核'] = '真人检查旧名单时的风险说明和撤销提示'
            row['处理方式'] = '需真人操作'
    must(len(rows)==305 and changes==6,'matrix')
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf,fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    for name,data in [('returning.json',(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()),
                      ('rechecked.csv',buf.getvalue().encode('utf-8-sig'))]:
        path = review/name
        if args.write:
            with path.open('xb') as f:
                f.write(data)
        must(path.read_bytes()==data,'changed '+name)
        print(name,ev.sha(path))
    print('total',len(seen),'evening',report['evening'],report['markers']['samples'],report['markers']['bytes'])


if __name__=='__main__':
    main()

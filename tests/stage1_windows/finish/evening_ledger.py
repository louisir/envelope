"""Append the three follow-ups separately. Preserve the earlier eight-run ledger."""
import argparse
import hashlib
import json
from pathlib import Path
from resilience_ledger import HERE, ev, must, previous
from invite_late_review import verify as invite
from offline_book_review import verify as book
from declines_review import verify as declines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('lib',type=Path)
    parser.add_argument('invitation',type=int)
    parser.add_argument('contacts',type=int)
    parser.add_argument('declined',type=int)
    parser.add_argument('--write',action='store_true')
    args = parser.parse_args()
    base, review = HERE/'retry', HERE/'review'
    old = review/'joined.json'
    must(ev.sha(old)=='6478e3c19ba68ff6240725163061eba5eb7016e32390453517693d7a62ffd78d' and
         ev.sha(review/'index.json')=='66b61dd03b5af771187f9ee1ce6305830af41adcc23f153945d101d58a214267',
         'previous ledgers')
    _,seen = previous()
    used = set()
    def add(path,count):
        candidate = ev.read(path/'candidate.json')
        must(candidate['vm'] and candidate['vm'] not in used,'vm workspace')
        used.add(candidate['vm'])
        ids = ev.read(path/'audit.json')['ids']
        must(len(ids)==len(set(ids))==count and seen.isdisjoint(ids),'id collision')
        seen.update(ids)
        return hashlib.sha256('\n'.join(sorted(ids)).encode()).hexdigest()
    for name in ev.read(review/'index.json')['real_batches']:
        add(HERE/name,24)
    for name,result in ev.read(old)['runs'].items():
        must(add(base/name,result['signed'])==result['ids_sha256'],'previous receipts')
    must(len(seen)==19800,'base')
    probe = ev.read(base/'preflight2/candidate.json')
    observed = base/'observe2'
    must(ev.sha(observed/'freeze.json')=='5722439ceb444ba382c5b806e666e379d625a590d3d11dfa84664bd450b48da4' and
         ev.sha(observed/'observer.json')=='37615ac846b9fdccb5094d8293f69bd084fc99cb594465d210d2e3a2387c2f53',
         'observer inputs')
    alt = ev.read(observed/'freeze.json')
    files = probe['frozen']['files']
    key = 'Envelope.Windows.Acceptance.dll'
    must(alt==dict(probe['frozen'],files={**files,key:alt['files'][key]}),'production drift')
    runs = {}
    for folder,check,n in ((observed/f'invite_late_{args.invitation}',invite,220),
                           (base/f'offline_book_{args.contacts}',book,40),
                           (base/f'declines_{args.declined}',declines,192)):
        result = check(folder,args.lib)
        candidate = ev.read(folder/'candidate.json')
        must(result['real'] and result['signed']==n and candidate['platforms']==probe['platforms'] and
             json.loads(json.dumps(result))==ev.read(folder/'verified.json'),'supplement')
        runs[folder.relative_to(base).as_posix()] = dict(result,ids_sha256=add(folder,n))
    report = dict(previous=ev.sha(old),additional=len(seen)-19800,evening=len(seen)-19106,
                  total=len(seen),runs=runs,formal_case_passed=False)
    body = json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2)+'\n'
    dest = review/'evening.json'
    if args.write:
        with dest.open('x',encoding='utf8',newline='\n') as f:
            f.write(body)
    must(dest.read_text('utf8')==body,'report drift')
    print('additional',report['additional'],'evening',report['evening'],'total',len(seen),ev.sha(dest))


if __name__=='__main__':
    main()

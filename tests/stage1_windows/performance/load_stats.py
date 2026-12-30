"""Secondary CPU analysis only. Never remove slow rows from the primary score."""
from pathlib import Path
from math import ceil
from statistics import median
from collections import Counter
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
import acceptance_live_monotonic as mono
from acceptance_evidence import read, write_new, sha


def stats(values):
    return dict(n=len(values),median=median(values),p95=sorted(values)[ceil(len(values)*.95)-1],
                maximum=max(values)) if values else dict(n=0)


def analyze(path):
    cpu=read(path/'host-cpu.json')['intervals']
    plan=read(path/'plan.json')['samples']
    inventory=read(path/'after.json')['replicas']['S1']['inventory']
    events=read(path/'events.json')
    groups=[read(p) for p in sorted(path.glob('mono-probe-*.json'))]
    clocks={d:[g[d] for g in groups] for d in events}
    rows=[]
    if len(cpu)!=len(plan):raise ValueError('CPU coverage')
    for i,(text,sender) in enumerate(plan.items()):
        if cpu[i]['index']!=i:raise ValueError('sample drift')
        row=mono.split_sample(sender,text,events,clocks,inventory)
        send,=[e for e in events[sender] if e['text']==text and e['type']=='send']
        click=mono.interval(clocks[sender],send['mono_session'],send['click_mono_ms'])[0]
        by_device={}
        render={}
        stored={}
        click_latest=mono.interval(clocks[sender],send['mono_session'],send['click_mono_ms'])[1]
        for target,eid in mono.destinations(sender,send['envelope_ids'],inventory).items():
            visible=next(e for e in events[target] if e.get('envelope_id')==eid and e.get('visible_mono_ms') is not None)
            render[target]=visible['visible_mono_ms']-visible['stored_mono_ms']
            if render[target]<0: raise ValueError('visible before commit')
            stored[target]=mono.interval(clocks[target],visible['mono_session'],visible['stored_mono_ms'])
            by_device[target]=mono.interval(clocks[target],visible['mono_session'],visible['visible_mono_ms'])[1]-click
        worst=max(by_device,key=by_device.get)
        if row['upper']!=by_device[worst]:raise ValueError('different maximum')
        rows.append(dict(row,cpu=cpu[i]['cpu_percent'],sender=sender,worst=worst,
                         render=render[worst],to_store=stored[worst][1]-click,
                         store_lower=stored[worst][0]-click_latest))
    def group(chosen):
        return dict(visible=stats([r['upper'] for r in chosen]),queue=stats([r['queue'] for r in chosen]),
                    worst_target_store_upper=stats([r['to_store'] for r in chosen]),
                    worst_target_store_to_visible=stats([r['render'] for r in chosen]),
                    worst_target_store_lower_over=sum(r['store_lower']>1000 for r in chosen),
                    slow_targets=dict(Counter(r['worst'] for r in chosen if r['upper']>1000)),
                    slow_lower=sum(r['lower']>1000 for r in chosen))
    return dict(temporal_association_only=True,cpu_sha256=sha(path/'host-cpu.json'),
                cpu=stats([r['cpu'] for r in rows]),all=group(rows),
                below55=group([r for r in rows if r['cpu']<55]),
                between=group([r for r in rows if 55<=r['cpu']<85]),
                high=group([r for r in rows if r['cpu']>=85]))


if __name__=='__main__':
    result=analyze(Path(sys.argv[1]))
    write_new(Path(sys.argv[2]),result)
    print(result)

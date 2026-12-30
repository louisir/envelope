"""Review a single scenario using its own unchanged content and signature checks."""
import importlib
from joined_run import scenario, CASES, FILES
from guarded_review import ev, must, report, Path


def verify(folder, lib):
    name = scenario(folder)
    c = ev.read(folder/'candidate.json')
    root = Path(__file__).resolve().parents[3]
    must(c['scenario']==name and set(FILES)<={Path(p).name for p in c['extra']}, 'candidate sources')
    for key, digest in c['extra'].items():
        must(ev.sha(root/key)==digest, 'source drift '+key)
    result = importlib.import_module(name+'_review').verify(folder, lib)
    must(result['signed']==CASES[name] and result['scenario']==name, 'inventory')
    return result


if __name__=='__main__':
    report(verify)

"""Prepare a fresh test source copy. No edits to the regular relay or signed clients."""
from pathlib import Path
import os,sys,shutil
here=Path(__file__).resolve().parent
root=here.parents[2]
work=Path(sys.argv[1]).resolve(strict=True)
if work.parent!=Path(os.environ['LOCALAPPDATA'])/'Temp' or not work.name.startswith('Envelope-D7-'):
    raise ValueError('private workspace')
src=work/'ops-src'
shutil.copytree(work/'src',src)
tests=Path('apps/envelope-server/tests')
for p in src.rglob('*'):
    if p.is_file() and p.read_bytes()!=(root/p.relative_to(src)).read_bytes():
        raise ValueError(p.name)


def change(s,a,b):
    if s.count(a)!=1:raise ValueError(a)
    return s.replace(a,b)


p=src/tests/'ha_runtime.rs'
s=p.read_text('utf8')
i=s.index('async fn serve_pair(')
j=s.index('fn request(',i)
dr=change(s[i:j],'async fn serve_pair(','async fn dr_pair(')
dr=change(dr,') -> Result<[HttpNode; 2]> {','    archives: Vec<ClusterConfigV2>,\n) -> Result<[HttpNode; 2]> {')
dr=change(dr,'format!("{node_id}.sqlite3")','format!("{node_id}.{}",if archives.is_empty() {"before"} else {"sqlite3"})')
dr=change(dr,'with_history(&admin.public.signing_public, vec![])','with_history(&admin.public.signing_public, archives.clone())')
p.write_text(s[:j]+dr+s[j:],'utf8')
p=src/tests/'support/tcp_interop.rs'
s=p.read_text('utf8')
s=change(s,'let [s1, s2] = serve_pair(','let [s1, s2] = dr_pair(')
s=change(s,'        Default::default(),','        Default::default(), vec![],')
s=change(s,'    let stop = dir.join("stop.json");','''    let previous = config;
    let (config, [s1,s2], tasks) = rehearse(dir,&etcd,&admin,&keys,&previous,[s1,s2],tasks).await?;
    let stop = dir.join("stop.json");''')
s=change(s,'    observed: &BTreeMap<String, u64>,','    observed: &BTreeMap<String, u64>, previous: &ClusterConfigV2,')
s=change(s,'            config,\n            RequestKind::RecordResult,',
    '            if auth.config_epoch == previous.config_epoch {previous} else {config},\n            RequestKind::RecordResult,')
for node in ('s1','s2'):
    prefix='audit(&'+node+', &expected, &rejected, &direct, &config, &observed'
    s=change(s,prefix+')',prefix+', &previous)')
p.write_text(s+'\n'+(here/'ops_recovery.rs').read_text('utf8'),'utf8')

"""In the lab copy only, audit a full twenty-member run with bounded pages."""
from pathlib import Path
import os
import shutil
import sys

root=Path(__file__).resolve().parents[3]
work=Path(sys.argv[1]).resolve(strict=True)
if work.parent!=Path(os.environ['LOCALAPPDATA'])/'Temp' or not work.name.startswith('Envelope-D7-'):
    raise ValueError('private workspace')
src=work/'capacity-src'
shutil.copytree(work/'src',src)
for p in src.rglob('*'):
    if p.is_file() and p.read_bytes()!=(root/p.relative_to(src)).read_bytes():
        raise ValueError(p.name)
p=src/'apps/envelope-server/tests/support/tcp_interop.rs'
s=p.read_text('utf8')


def replace(a,b,count=1):
    global s
    if s.count(a)!=count:raise ValueError(a)
    s=s.replace(a,b)


# Only the test host inventory is enlarged. Keep product page sizes, quotas,
# receipt verification, and the independent replica equality check intact.
for name in ('node','s1'):
    replace(name+'.coordinator.control.read_prefix("result_inbox").await?',"""{
        let mut entries = BTreeMap::new();
        let mut cursor: Option<String> = None;
        loop {
            let page = """+name+""".coordinator.control.scan_prefix(
                "result_inbox", cursor.as_deref(), 1000).await?;
            let count = entries.len() + page.entries.len();
            ensure!(count <= 1260 && (!page.more || !page.entries.is_empty()), "guard page");
            entries.extend(page.entries);
            ensure!(entries.len() == count, "duplicate guard");
            if !page.more { break; }
            cursor = entries.keys().next_back().cloned();
        }
        entries
    }""")
for kind in ('mailbox','recipient_result'):
    replace('store.objects_by_kind("'+kind+'", "", 1000).await?',"""{
        let mut rows = Vec::new();
        let mut cursor = String::new();
        loop {
            let page = store.objects_by_kind("KIND", &cursor, 1000).await?;
            if page.is_empty() { break; }
            for item in page {
                ensure!(item.key > cursor && rows.len() < 1260, "object page");
                cursor = item.key.clone();
                rows.push(item);
            }
        }
        rows
    }""".replace("KIND",kind))
replace('ids.len() < 1000','ids.len() <= 1260',2)
p.write_text(s,'utf8')


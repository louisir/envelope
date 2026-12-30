"""Insert three lost responses in an isolated Rust lab copy only."""
import os
from pathlib import Path
import sys

root=Path(sys.argv[1]).resolve(strict=True)
if root.parent != Path(os.environ['LOCALAPPDATA'])/'Temp' or not root.name.startswith('Envelope-D7-'):
    raise ValueError('temporary workspace only')
rel=Path('apps/envelope-server/src/ha/coordinator.rs')
target=root/'src'/rel
source=rel.read_text('utf8')
if target.is_symlink() or target.resolve()!=target or target.read_text('utf8')!=source:
    raise ValueError('source mismatch')
# Fail once before the write, once after the inbox CAS and once after replication.
# The controller activates this only for its own private relay process.
for old,new in [
 ('match self.record_result_once(request).await {','''match self.record_result_once(request).await {'''),
 ('let _writer=self.result_gate(&object_key).lock().await;', '''let _writer=self.result_gate(&object_key).lock().await;
        static ATTEMPT:std::sync::atomic::AtomicUsize=std::sync::atomic::AtomicUsize::new(0);
        let fault=if std::env::var("ENVELOPE_D7_TEST").as_deref()==Ok("lost") {
            ATTEMPT.fetch_add(1,std::sync::atomic::Ordering::SeqCst)+1
        } else {0};
        let inject=|n| -> Result<()> {
            if fault==n {
                eprintln!("D7 dropped result response point {}",n);
                return Err(anyhow::anyhow!("lab transport deadline").context(super::control::RpcExhausted))
            }
            Ok(())
        };
        inject(1)?;'''),
 ('break wake_sender;', 'inject(3)?; break wake_sender;'),
 ('erase a real delivered result.\n        match self.submit(request).await {','''erase a real delivered result.
        let committed=self.submit(request).await;
        if committed.is_ok() {inject(5)?;}
        match committed {''')]:
    if source.count(old)!=1:raise ValueError((old,source.count(old)))
    source=source.replace(old,new)
target.write_text(source,'utf8')


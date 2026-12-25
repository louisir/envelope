//! Outstanding-delivery accounting. All deltas and the per-envelope ledger are
//! committed in the same fenced etcd transaction as the authoritative decision.
//! Payloads/decisions remain available for recovery; releasing quota is not GC.
use super::*;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct CapacityLimits {
    pub mailbox_messages: u64,
    pub mailbox_bytes: u64,
    pub global_bytes: u64,
    /// New ciphertext admission budget per business DB, including its WAL.
    pub database_bytes: u64,
}
impl Default for CapacityLimits {
    fn default() -> Self {
        Self { mailbox_messages: 1000, mailbox_bytes: 256*1024*1024,
            global_bytes: 1024*1024*1024, database_bytes: 64*1024*1024*1024 }
    }
}
impl CapacityLimits {
    pub fn validate(&self) -> Result<()> {
        ensure!(self.mailbox_messages > 0 && self.mailbox_messages <= i64::MAX as u64,
            "invalid capacity.mailbox_messages");
        ensure!(self.mailbox_bytes > 0 && self.global_bytes >= self.mailbox_bytes
            && self.global_bytes <= i64::MAX as u64, "invalid capacity byte limits");
        ensure!(self.database_bytes >= 32*1024*1024 && self.database_bytes <= i64::MAX as u64,
            "capacity.database_bytes must reserve at least 32 MiB");
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn capacity_configuration_is_bounded_and_partial_defaults_are_explicit() {
        CapacityLimits::default().validate().unwrap();
        let configured:CapacityLimits=serde_json::from_str(r#"{"mailbox_messages":2000,"global_bytes":2147483648}"#).unwrap();
        configured.validate().unwrap();
        assert_eq!(configured.mailbox_messages,2000);
        assert_eq!(configured.mailbox_bytes,256*1024*1024);
        for invalid in [CapacityLimits {mailbox_messages:0,..CapacityLimits::default()},
            CapacityLimits {mailbox_bytes:0,..CapacityLimits::default()},
            CapacityLimits {global_bytes:1,..CapacityLimits::default()},
            CapacityLimits {database_bytes:1,..CapacityLimits::default()}] {
            assert!(invalid.validate().is_err());
        }
        assert!(serde_json::from_str::<CapacityLimits>(r#"{"mailbox_mesages":2000}"#).is_err());
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Reservation { recipient: String, bytes: u64, released: bool }

#[derive(Clone)]
pub(super) struct QuotaEvent { key: String, recipient: String, bytes: u64, terminal: bool, existing: bool }
impl QuotaEvent {
    fn ledger_key(&self) -> String { format!("quota/{}", digest(self.key.as_bytes())) }
    fn mailbox_key(&self) -> String { format!("usage/{}", digest(self.recipient.as_bytes())) }
    pub(super) fn keys(&self) -> Vec<String> {
        vec![self.ledger_key(),self.mailbox_key(),"usage/global".into(),format!("staged/{}",self.key)]
    }
}

impl Coordinator {
    pub fn with_capacity(mut self, limits: CapacityLimits) -> Result<Self> {
        limits.validate()?; self.capacity = limits; Ok(self)
    }

    pub(super) async fn ensure_capacity_policy(&self, session: &LeaderSession) -> Result<()> {
        let key=format!("capacity/policy/{}",self.config.config_epoch.0);
        let value=serde_json::to_vec(&(2u32,&self.capacity))?;
        let snapshot=self.control.snapshot(&[&key]).await?;
        if let Some(entry)=snapshot.entries.get(&key) {
            ensure!(entry.value==value,"NOT_READY: capacity policy mismatch; change config epoch on both nodes");
        } else {
            ensure!(self.control.guarded_txn(session,false,&[Guard::Missing(key.clone())],
                &[Change::Put(key,value)]).await?,"NOT_READY: capacity policy initialization raced");
        }
        Ok(())
    }

    pub(super) async fn verify_capacity_policy(&self) -> Result<()> {
        let key=format!("capacity/policy/{}",self.config.config_epoch.0);
        let snapshot=self.control.snapshot(&[&key]).await?;
        ensure!(snapshot.entries.get(&key).is_some_and(|e|
            e.value==serde_json::to_vec(&(2u32,&self.capacity)).unwrap()),
            "NOT_READY: replica capacity policy mismatch");
        Ok(())
    }

    pub(super) fn check_storage_admission(&self, operation: &PreparedOperation) -> Result<()> {
        if operation.actor_id == expiry_actor(&self.config.cluster_id) { return Ok(()) }
        let auth: RequestAuth=serde_json::from_slice(&operation.authorization)?;
        // Intro sessions, routes and roster metadata create durable prepares
        // too. Keep the reserve available for receipts and ordered expiry.
        if auth.request_kind == RequestKind::RecordResult {return Ok(())}
        let path=self.store.path();
        let wal=std::path::PathBuf::from(format!("{}-wal",path.display()));
        let mut used=0u64;
        for p in [path,wal.as_path()] {
            match std::fs::metadata(p) {
                Ok(m)=>used=used.checked_add(m.len()).context("database size overflow")?,
                Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{},
                Err(e)=>return Err(e.into()),
            }
        }
        // Reserve room for terminal results, SQLite/WAL amplification and races
        // among the four bounded prepares. Never block result/expiry on quota.
        let reserve=(operation.encoded()?.len() as u64).checked_mul(8)
            .and_then(|n|n.checked_add(16*1024*1024)).context("database reserve overflow")?;
        ensure!(used.checked_add(reserve).is_some_and(|n|n<=self.capacity.database_bytes),
            "RATE_LIMITED: retained database capacity; archive/provision storage before admitting more");
        Ok(())
    }

    pub(super) fn quota_event(operation: &PreparedOperation) -> Result<Option<QuotaEvent>> {
        if let Some(change)=operation.changes.iter().find(|c|c.kind=="mailbox") {
            let record:business::MailRecord=serde_json::from_slice(&change.value)?;
            return Ok(Some(QuotaEvent {key:change.key.clone(),recipient:record.binding.recipient_key_id,
                bytes:record.byte_len,terminal:change.terminal,existing:change.expected_version>0}));
        }
        if let Some(change)=operation.changes.iter().find(|c|c.kind=="recipient_result" && c.terminal) {
            let record:business::ResultRecord=serde_json::from_slice(&change.value)?;
            return Ok(Some(QuotaEvent {key:business::result_key(&record.result)?,
                recipient:record.result.recipient_key_id,bytes:0,terminal:true,existing:false}));
        }
        Ok(None)
    }

    pub(super) fn quota_changes(&self,event:&QuotaEvent,snapshot:&ControlSnapshot,
        guards:&mut Vec<Guard>,writes:&mut Vec<Change>)->Result<()> {
        let ledger_key=event.ledger_key();
        let entry=snapshot.entries.get(&ledger_key);
        let old=entry.map(|e|serde_json::from_slice::<Reservation>(&e.value)).transpose()?;
        let stage_key=format!("staged/{}",event.key);
        let staged=snapshot.entries.get(&stage_key).map(|e|serde_json::from_slice::<Staged>(&e.value)).transpose()?;
        let bytes=if event.bytes>0 {event.bytes} else {staged.as_ref().map(|s|s.byte_len).unwrap_or(0)};
        if let Some(old)=&old {
            ensure!(old.recipient==event.recipient && (event.bytes==0 || old.bytes==event.bytes),"ID_CONFLICT: quota binding");
            ensure!(!old.released || event.terminal,"ID_CONFLICT: released delivery cannot become pending");
        }
        let was_charged=old.as_ref().map(|r|!r.released).unwrap_or(event.existing || staged.is_some());
        // Detached results before any server submission have no reservation.
        if old.is_none() && !was_charged && bytes==0 {return Ok(())}
        let delta=if event.terminal {if was_charged {-1} else {0}}
            else if !was_charged {1} else {0};
        let reservation=Reservation {recipient:event.recipient.clone(),bytes:old.as_ref().map(|r|r.bytes).unwrap_or(bytes),
            released:event.terminal};
        guards.push(entry_guard(&ledger_key,entry));
        guards.push(entry_guard(&stage_key,snapshot.entries.get(&stage_key)));
        writes.push(Change::Put(ledger_key,serde_json::to_vec(&reservation)?));
        for (key,max_bytes,max_count) in [(event.mailbox_key(),self.capacity.mailbox_bytes,self.capacity.mailbox_messages),
            ("usage/global".into(),self.capacity.global_bytes,u64::MAX)] {
            if delta==0 {continue}
            let entry=snapshot.entries.get(&key);
            let mut usage=entry.map(|e|serde_json::from_slice::<Usage>(&e.value)).transpose()?.unwrap_or_default();
            if delta>0 {
                usage.bytes=usage.bytes.checked_add(reservation.bytes).context("usage overflow")?;
                usage.count=usage.count.checked_add(1).context("usage overflow")?;
                ensure!(usage.bytes<=max_bytes && usage.count<=max_count,"RATE_LIMITED: mailbox capacity");
            } else {
                usage.bytes=usage.bytes.checked_sub(reservation.bytes).context("NOT_READY: quota byte underflow")?;
                usage.count=usage.count.checked_sub(1).context("NOT_READY: quota count underflow")?;
            }
            guards.push(entry_guard(&key,entry));
            writes.push(Change::Put(key,serde_json::to_vec(&usage)?));
        }
        Ok(())
    }

    /// One-time, idempotent migration of already committed legacy terminal rows.
    /// The exact applied head, object version, ledger and counters are CAS fenced.
    pub async fn reclaim_terminal_quota(&self,after:&str,limit:u32)->Result<Option<String>> {
        let (session,_)=self.barrier().await?;
        let objects=self.store.objects_by_kind("mailbox",after,limit).await?;
        let mut cursor=None;
        for object in objects {
            cursor=Some(object.key.clone());
            if !object.terminal {continue}
            let record:business::MailRecord=serde_json::from_slice(&object.value)?;
            let event=QuotaEvent {key:object.key.clone(),recipient:record.binding.recipient_key_id,
                bytes:record.byte_len,terminal:true,existing:true};
            let _commit=self.commit.lock().await;
            let object_key=format!("objects/{}",object.key);
            let mut keys=event.keys(); keys.push(object_key.clone());
            let snapshot=self.control.snapshot(&keys.iter().map(String::as_str).collect::<Vec<_>>()).await?;
            let current=snapshot.entries.get(&object_key).context("NOT_READY: terminal control guard missing")?;
            let guard:ObjectGuard=serde_json::from_slice(&current.value)?;
            if guard.version!=object.version || !guard.terminal {continue}
            if snapshot.entries.get(&event.ledger_key()).is_some_and(|e|
                serde_json::from_slice::<Reservation>(&e.value).is_ok_and(|r|r.released)) {continue}
            let mut guards=vec![Guard::Value("head".into(),snapshot.head.value.clone()),entry_guard(&object_key,Some(current))];
            let mut writes=vec![];
            self.quota_changes(&event,&snapshot,&mut guards,&mut writes)?;
            ensure!(self.control.guarded_txn(&session,true,&guards,&writes).await?,"NOT_READY: quota migration raced");
        }
        Ok(cursor)
    }
}

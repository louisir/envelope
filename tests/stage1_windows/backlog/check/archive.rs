// Recheck accepted, archived result uploads against observed HTTP response times.
// No live traffic, signing, state updates or control-store reconstruction.
use anyhow::{ensure, Result};
use envelope_server_core::ha::{ClusterConfigV2,RecordResultBody,RequestAuth,RequestKind};
use serde_json::Value;
use std::io::{self,BufRead};
fn main() -> Result<()> {
    let mut input=io::stdin().lock().lines();
    let relay: Value=serde_json::from_str(&input.next().unwrap()?)?;
    let cfg: ClusterConfigV2=serde_json::from_value(relay["config"].clone())?;
    let admin=relay["admin_public"].as_str().unwrap();
    let mut count=0;
    let mut max_diff=0;
    for line in input {
        let (seen,encoded,body):(u64,String,String)=serde_json::from_str(&line?)?;
        let auth:RequestAuth=serde_json::from_str(&encoded)?;
        let proof:RecordResultBody=serde_json::from_str(&body)?;
        cfg.verify(admin,seen)?;
        auth.verify(&proof.recipient_contact,&cfg,RequestKind::RecordResult,body.as_bytes(),seen,300_000)?;
        max_diff=max_diff.max(seen.abs_diff(auth.requested_at.0));
        count+=1;
    }
    ensure!(count>0,"empty inventory");
    println!("{count} {max_diff}");
    Ok(())
}

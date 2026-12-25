pub mod v2;

/// Both server versions and the recovery tool must contend for the same lock.
pub fn lock_database(path: &std::path::Path) -> anyhow::Result<std::fs::File> {
    use anyhow::Context;
    use fs2::FileExt;

    if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent)?;
    }
    let lock = std::fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .read(true)
        .write(true)
        .open(path.with_extension("v2.lock"))?;
    lock.try_lock_exclusive()
        .context("database already owned by another process")?;
    Ok(lock)
}

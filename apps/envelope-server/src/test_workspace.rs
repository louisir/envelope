use std::{
    fs,
    io::ErrorKind,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

/// Two Windows threads can read the same nanosecond timestamp. Claim each
/// test directory atomically before creating a database or an etcd namespace.
pub fn reserve(scope: &str) -> (u128, PathBuf) {
    // Keep disposable etcd/SQLite data on the same volume as a caller's
    // isolated Cargo artifacts. No existing directories are reused or deleted.
    let base = std::env::var_os("CARGO_TARGET_DIR")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target"))
        .join(scope);
    let first = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    reserve_from(&base, first)
}

pub(super) fn reserve_from(base: &Path, mut stamp: u128) -> (u128, PathBuf) {
    fs::create_dir_all(base).unwrap();
    loop {
        let dir = base.join(stamp.to_string());
        match fs::create_dir(&dir) {
            Ok(()) => return (stamp, dir),
            Err(error) if error.kind() == ErrorKind::AlreadyExists => stamp += 1,
            Err(error) => panic!("failed to reserve {}: {error}", dir.display()),
        }
    }
}

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use thiserror::Error;
use uuid::Uuid;
use zip::write::SimpleFileOptions;
use zip::{AesMode, CompressionMethod, ZipArchive, ZipWriter};

const BUNDLE_ID_FILE: &str = "envelope-bundle-id.txt";
const PAYLOAD_FILE: &str = "payload.bin";
const MAX_ID_BYTES: u64 = 1024;
// JSON byte arrays use up to four bytes per carrier byte, plus metadata.
const MAX_PAYLOAD_JSON: u64 = 4 * 64 * 1024 * 1024 + 1024 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BundleManifest {
    pub bundle_version: u16,
    pub bundle_id: String,
    pub created_at_unix_ms: u128,
    pub carriers: Vec<CarrierEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CarrierEntry {
    pub file_name: String,
    pub sha256: String,
    pub byte_len: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct BundlePayload {
    manifest: BundleManifest,
    carriers: Vec<CarrierPayload>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct CarrierPayload {
    file_name: String,
    bytes: Vec<u8>,
}

#[derive(Debug, Clone)]
pub struct ExtractedBundle {
    pub manifest: BundleManifest,
    pub carrier_paths: Vec<PathBuf>,
}

#[derive(Debug, Error)]
pub enum BundleError {
    #[error("io error: {0}")]
    Io(#[from] std::io::Error),
    #[error("zip error: {0}")]
    Zip(#[from] zip::result::ZipError),
    #[error("json error: {0}")]
    Json(#[from] serde_json::Error),
    #[error("invalid carrier file name")]
    InvalidCarrierName,
    #[error("invalid bundle ID, version, encryption, or carrier manifest")]
    InvalidBundle,
    #[error("bundle exceeds the supported size limit")]
    TooLarge,
    #[error("carrier hash mismatch for {file_name}")]
    HashMismatch { file_name: String },
    #[error("payload is missing carrier {file_name}")]
    MissingCarrier { file_name: String },
    #[error("system time is before unix epoch")]
    InvalidSystemTime,
}

pub type Result<T> = std::result::Result<T, BundleError>;

pub fn create_encrypted_zip(
    carrier_path: impl AsRef<Path>,
    output_zip_path: impl AsRef<Path>,
    password: &str,
    bundle_id: Option<String>,
) -> Result<BundleManifest> {
    let carrier_path = carrier_path.as_ref();
    if password.is_empty() {
        return Err(BundleError::InvalidBundle);
    }
    let file_name = safe_file_name(carrier_path)?;
    let bundle_id = bundle_id.unwrap_or_else(|| Uuid::new_v4().to_string());
    validate_id(&bundle_id)?;
    let carrier_bytes = read_bounded(File::open(carrier_path)?, MAX_PAYLOAD_JSON / 2)?;
    let manifest = BundleManifest {
        bundle_version: 1,
        bundle_id: bundle_id.clone(),
        created_at_unix_ms: now_unix_ms()?,
        carriers: vec![CarrierEntry {
            file_name: file_name.clone(),
            sha256: sha256_hex(&carrier_bytes),
            byte_len: carrier_bytes.len() as u64,
        }],
    };

    let payload = BundlePayload {
        manifest: manifest.clone(),
        carriers: vec![CarrierPayload {
            file_name,
            bytes: carrier_bytes,
        }],
    };
    let encoded = serde_json::to_vec(&payload)?;
    if encoded.len() as u64 > MAX_PAYLOAD_JSON {
        return Err(BundleError::TooLarge);
    }
    let path = output_zip_path.as_ref();
    let output = File::create_new(path)?;
    if let Err(error) = write_archive(output, &bundle_id, &encoded, password) {
        let _ = fs::remove_file(path);
        return Err(error);
    }
    Ok(manifest)
}

fn write_archive(output: File, bundle_id: &str, encoded: &[u8], password: &str) -> Result<()> {
    let mut writer = ZipWriter::new(output);

    let id_options = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    writer.start_file(BUNDLE_ID_FILE, id_options)?;
    writer.write_all(bundle_id.as_bytes())?;

    let encrypted_options = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Deflated)
        .with_aes_encryption(AesMode::Aes256, password);

    writer.start_file(PAYLOAD_FILE, encrypted_options)?;
    writer.write_all(encoded)?;

    writer.finish()?.sync_all()?;
    Ok(())
}

pub fn read_bundle_id(zip_path: impl AsRef<Path>) -> Result<String> {
    let input = File::open(zip_path)?;
    let mut archive = ZipArchive::new(input)?;
    archive_id(&mut archive)
}

fn read_bounded(reader: impl Read, limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader.take(limit + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > limit {
        return Err(BundleError::TooLarge);
    }
    Ok(bytes)
}

fn validate_id(id: &str) -> Result<()> {
    if id.is_empty()
        || id.trim() != id
        || id.len() as u64 > MAX_ID_BYTES
        || id.chars().any(char::is_control)
    {
        return Err(BundleError::InvalidBundle);
    }
    Ok(())
}

fn archive_id(archive: &mut ZipArchive<File>) -> Result<String> {
    let bytes = read_bounded(archive.by_name(BUNDLE_ID_FILE)?, MAX_ID_BYTES)?;
    let id = String::from_utf8(bytes).map_err(|_| BundleError::InvalidBundle)?;
    validate_id(&id)?;
    Ok(id)
}

pub fn extract_encrypted_zip(
    zip_path: impl AsRef<Path>,
    output_dir: impl AsRef<Path>,
    password: &str,
) -> Result<ExtractedBundle> {
    let input = File::open(zip_path)?;
    let mut archive = ZipArchive::new(input)?;
    let bundle_id = archive_id(&mut archive)?;
    let index = archive
        .index_for_name(PAYLOAD_FILE)
        .ok_or(BundleError::InvalidBundle)?;
    if !matches!(
        archive
            .get_aes_verification_key_and_salt(index)?
            .map(|aes| aes.aes_mode),
        Some(AesMode::Aes256)
    ) {
        return Err(BundleError::InvalidBundle);
    }

    let payload: BundlePayload = {
        let file = archive.by_name_decrypt(PAYLOAD_FILE, password.as_bytes())?;
        if !file.encrypted() || !file.is_file() {
            return Err(BundleError::InvalidBundle);
        }
        let payload_json = read_bounded(file, MAX_PAYLOAD_JSON)?;
        serde_json::from_slice(&payload_json)?
    };

    if payload.manifest.bundle_version != 1
        || payload.manifest.bundle_id != bundle_id
        || payload.carriers.is_empty()
        || payload.manifest.carriers.len() != payload.carriers.len()
    {
        return Err(BundleError::InvalidBundle);
    }
    let mut contents: HashMap<_, _> = payload
        .carriers
        .into_iter()
        .map(|item| (item.file_name, item.bytes))
        .collect();
    let mut files = Vec::new();
    let mut names = HashSet::new();
    for carrier in &payload.manifest.carriers {
        validate_plain_file_name(&carrier.file_name)?;
        if !names.insert(carrier.file_name.to_lowercase()) {
            return Err(BundleError::InvalidCarrierName);
        }
        let bytes =
            contents
                .remove(&carrier.file_name)
                .ok_or_else(|| BundleError::MissingCarrier {
                    file_name: carrier.file_name.clone(),
                })?;

        if bytes.len() as u64 != carrier.byte_len || sha256_hex(&bytes) != carrier.sha256 {
            return Err(BundleError::HashMismatch {
                file_name: carrier.file_name.clone(),
            });
        }

        let out_path = output_dir.as_ref().join(&carrier.file_name);
        files.push((out_path, bytes));
    }

    // Validate every carrier before creating files. Never follow existing
    // destinations or truncate a file owned by the user.
    fs::create_dir_all(output_dir.as_ref())?;
    let mut carrier_paths = Vec::new();
    for (out_path, bytes) in files {
        let result = File::create_new(&out_path).and_then(|mut file| {
            carrier_paths.push(out_path);
            file.write_all(&bytes)
        });
        if let Err(error) = result {
            for path in &carrier_paths {
                let _ = fs::remove_file(path);
            }
            return Err(error.into());
        }
    }

    Ok(ExtractedBundle {
        manifest: payload.manifest,
        carrier_paths,
    })
}

fn safe_file_name(path: &Path) -> Result<String> {
    let file_name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(BundleError::InvalidCarrierName)?;
    validate_plain_file_name(file_name)?;
    Ok(file_name.to_string())
}

fn validate_plain_file_name(file_name: &str) -> Result<()> {
    let stem = file_name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    let reserved = matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || ["COM", "LPT"].iter().any(|prefix| {
        stem.strip_prefix(prefix)
            .is_some_and(|n| !n.is_empty() && "123456789¹²³".contains(n) && n.chars().count() == 1)
    });
    if file_name.is_empty()
        || file_name.contains(['/', '\\', ':', '*', '?', '"', '<', '>', '|'])
        || file_name.chars().any(char::is_control)
        || file_name.ends_with(['.', ' '])
        || reserved
    {
        return Err(BundleError::InvalidCarrierName);
    }
    Ok(())
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn now_unix_ms() -> Result<u128> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| BundleError::InvalidSystemTime)?
        .as_millis())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zip_round_trip_never_overwrites_carriers() {
        let root = std::env::temp_dir().join(format!("envelope-bundle-{}", Uuid::new_v4()));
        fs::create_dir(&root).unwrap();
        let carrier = root.join("信封.png");
        fs::write(&carrier, b"original").unwrap();
        let archive = root.join("bundle.zip");
        assert!(create_encrypted_zip(&carrier, &archive, "", None).is_err());
        assert!(!archive.exists());
        let manifest = create_encrypted_zip(&carrier, &archive, "test", None).unwrap();
        assert_eq!(read_bundle_id(&archive).unwrap(), manifest.bundle_id);
        let out = root.join("extracted");
        assert!(extract_encrypted_zip(&archive, &out, "wrong").is_err());
        assert!(!out.exists());
        let extracted = extract_encrypted_zip(&archive, &out, "test").unwrap();
        let path = &extracted.carrier_paths[0];
        assert_eq!(fs::read(path).unwrap(), b"original");
        fs::write(path, b"keep").unwrap();
        assert!(extract_encrypted_zip(&archive, &out, "test").is_err());
        assert_eq!(fs::read(path).unwrap(), b"keep");
        assert!(create_encrypted_zip(&carrier, &carrier, "test", None).is_err());
        assert_eq!(fs::read(carrier).unwrap(), b"original");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn unencrypted_or_inconsistent_manifests_leave_no_output() {
        let root = std::env::temp_dir().join(format!("envelope-invalid-{}", Uuid::new_v4()));
        fs::create_dir(&root).unwrap();
        for (id, size, encrypted) in [("id", 1, false), ("other", 1, true), ("id", 2, true)] {
            let archive = root.join("bundle.zip");
            let mut writer = ZipWriter::new(File::create(&archive).unwrap());
            writer
                .start_file(BUNDLE_ID_FILE, SimpleFileOptions::default())
                .unwrap();
            writer.write_all(b"id").unwrap();
            let options = SimpleFileOptions::default();
            let options = if encrypted {
                options.with_aes_encryption(AesMode::Aes256, "test")
            } else {
                options
            };
            writer.start_file(PAYLOAD_FILE, options).unwrap();
            let data = serde_json::json!({
                "manifest": {"bundle_version":1,"bundle_id":id,"created_at_unix_ms":1,
                    "carriers":[{"file_name":"x.png","sha256":sha256_hex(&[1]),"byte_len":size}]},
                "carriers":[{"file_name":"x.png","bytes":[1]}]
            });
            writer
                .write_all(&serde_json::to_vec(&data).unwrap())
                .unwrap();
            writer.finish().unwrap();
            let out = root.join("out");
            assert!(extract_encrypted_zip(&archive, &out, "test").is_err());
            assert!(!out.exists());
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn filenames_are_portable_and_reads_are_bounded() {
        for name in [
            "../x",
            "C:relative",
            "file:stream",
            "CON.txt",
            "lpt1",
            "x.",
            "x ",
            "..",
        ] {
            assert!(validate_plain_file_name(name).is_err(), "{name}");
        }
        assert!(read_bounded(&b"1234"[..], 3).is_err());
        assert_eq!(read_bounded(&b"123"[..], 3).unwrap(), b"123");
    }
}

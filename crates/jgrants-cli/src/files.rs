//! Attachment storage and local document reading without an MCP process.
//!
//! Unix writes use anchored directory descriptors and no-follow operations.
//! The non-Unix implementation rejects symlinks (and Windows reparse points)
//! and publishes atomically, but cannot pin every ancestor against concurrent
//! directory replacement with the portable filesystem API.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use unicode_casefold::UnicodeCaseFold;
use unicode_general_category::{get_general_category, GeneralCategory};
use unicode_normalization::UnicodeNormalization;

use crate::error::{AppError, Result};

const KINDS: [&str; 3] = [
    "application_guidelines",
    "outline_of_grant",
    "application_form",
];
const DATA_KEYS: [&str; 4] = ["data", "file_data", "base64", "content_base64"];
const MAX_FILE_BYTES: usize = 25 * 1024 * 1024;
const MAX_TOTAL_BYTES: usize = 100 * 1024 * 1024;
const MAX_ATTACHMENTS: usize = 1024;
const CONVERTER_STDOUT_LIMIT: u64 = 32 * 1024 * 1024;
const CONVERTER_STDERR_LIMIT: u64 = 256 * 1024;
const CONVERTER_TIMEOUT: Duration = Duration::from_secs(60);
const DIAGNOSTIC_TIMEOUT: Duration = Duration::from_secs(10);
const DIAGNOSTIC_OUTPUT_LIMIT: u64 = 64 * 1024;
const CONVERTER_PROTOCOL: &str = "1.0";
static INTERRUPTED: AtomicBool = AtomicBool::new(false);
static CONVERTER_ACTIVE: AtomicBool = AtomicBool::new(false);

/// Ask an active converter to stop and report whether its cleanup must finish.
/// Callers may exit immediately when false: a later converter checks the flag
/// before spawning, closing the race with the signal handler.
pub fn request_interrupt() -> bool {
    INTERRUPTED.store(true, Ordering::SeqCst);
    CONVERTER_ACTIVE.load(Ordering::SeqCst)
}

fn check_interrupted() -> Result<()> {
    if INTERRUPTED.load(Ordering::SeqCst) {
        Err(AppError::new("INTERRUPTED", "処理を中断しました。", 130))
    } else {
        Ok(())
    }
}

#[derive(Debug)]
struct Attachment<'a> {
    kind: &'static str,
    index: usize,
    name: Cow<'a, str>,
    data: Option<&'a Value>,
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64().is_some_and(|number| number != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

fn attachment<'a>(kind: &'static str, index: usize, value: &'a Value) -> Result<Attachment<'a>> {
    let object = value.as_object().ok_or_else(|| {
        AppError::new(
            "INVALID_ATTACHMENT",
            format!("{kind} の添付情報が不正です。"),
            3,
        )
    })?;
    let name = object
        .get("name")
        .filter(|item| truthy(item))
        .or_else(|| object.get("file_name").filter(|item| truthy(item)));
    let name = match name {
        None => Cow::Owned(format!("{kind}_{index}.bin")),
        Some(Value::String(name)) => Cow::Borrowed(name.as_str()),
        _ => {
            return Err(AppError::new(
                "INVALID_ATTACHMENT",
                format!("{kind} のファイル名が文字列ではありません。"),
                3,
            ))
        }
    };
    let data = object
        .get("data")
        .filter(|value| !value.is_null())
        .or_else(|| object.get("file_data"));
    Ok(Attachment {
        kind,
        index,
        name,
        data,
    })
}

fn attachments(detail: &Value) -> Result<Vec<Attachment<'_>>> {
    let object = detail.as_object().ok_or_else(|| {
        AppError::new(
            "INVALID_RESPONSE",
            "補助金詳細がオブジェクトではありません。",
            3,
        )
    })?;
    let mut result = Vec::new();
    for kind in KINDS {
        let count = match object.get(kind) {
            Some(Value::Array(items)) => items.len(),
            Some(Value::Object(_)) => 1,
            _ => 0,
        };
        if count > MAX_ATTACHMENTS - result.len() {
            return Err(AppError::new(
                "TOO_MANY_ATTACHMENTS",
                "添付資料は1回に1024件まで扱えます。",
                4,
            ));
        }
        match object.get(kind) {
            None | Some(Value::Null) => {}
            Some(value @ Value::Object(_)) => result.push(attachment(kind, 1, value)?),
            Some(Value::Array(items)) => {
                for (index, value) in items.iter().enumerate() {
                    result.push(attachment(kind, index + 1, value)?);
                }
            }
            _ => {
                return Err(AppError::new(
                    "INVALID_ATTACHMENT",
                    format!("{kind} の形式が不正です。"),
                    3,
                ))
            }
        }
    }
    Ok(result)
}

/// Describe object/list/null attachments without cloning any Base64 contents.
pub fn attachment_metadata(detail: &Value) -> Result<Value> {
    let result: Vec<Value> = attachments(detail)?.iter().map(|item| {
        json!({
            "kind": item.kind, "index": item.index, "name": item.name,
            "available": item.data.and_then(Value::as_str).is_some_and(|data| !data.trim().is_empty()),
        })
    }).collect();
    Ok(Value::Array(result))
}

fn strip_payload(value: &Value) -> Value {
    match value {
        Value::Object(object) => Value::Object(
            object
                .iter()
                .filter(|(key, _)| !DATA_KEYS.contains(&key.as_str()))
                .map(|(key, value)| (key.clone(), strip_payload(value)))
                .collect(),
        ),
        Value::Array(items) => Value::Array(items.iter().map(strip_payload).collect()),
        other => other.clone(),
    }
}

/// Rebuild metadata, skipping payload values before cloning them.
///
/// Call `attachment_metadata` first when input validation is needed: this
/// function is intentionally infallible to match the service-layer interface.
pub fn strip_attachment_data(detail: &Value) -> Value {
    match detail {
        Value::Object(object) => Value::Object(
            object
                .iter()
                .map(|(key, value)| {
                    let copied = if KINDS.contains(&key.as_str()) {
                        match value {
                            Value::Object(_) | Value::Array(_) | Value::Null => {
                                strip_payload(value)
                            }
                            // Never expose a malformed scalar that might itself be a payload.
                            _ => Value::Null,
                        }
                    } else {
                        value.clone()
                    };
                    (key.clone(), copied)
                })
                .collect(),
        ),
        other => other.clone(),
    }
}

fn split_suffix(name: &str) -> (&str, &str) {
    match name.rfind('.') {
        Some(index) if index > 0 && index + 1 < name.len() => (&name[..index], &name[index..]),
        _ => (name, ""),
    }
}

fn truncate_bytes(value: &str, limit: usize) -> &str {
    let mut end = value.len().min(limit);
    while !value.is_char_boundary(end) {
        end -= 1;
    }
    &value[..end]
}

fn safe_filename(name: &str, fallback: &str) -> String {
    let normalized: String = name
        .nfc()
        .map(|character| {
            let other = matches!(
                get_general_category(character),
                GeneralCategory::Control
                    | GeneralCategory::Format
                    | GeneralCategory::Surrogate
                    | GeneralCategory::PrivateUse
                    | GeneralCategory::Unassigned
            );
            if other || "<>:\"/\\|?*".contains(character) {
                '_'
            } else {
                character
            }
        })
        .collect();
    let mut name = normalized.trim_matches([' ', '.']).to_owned();
    if name.is_empty() {
        name = fallback.to_owned();
    }
    let (mut stem, mut suffix) = split_suffix(&name);
    if suffix.len() > 32 {
        stem = &name;
        suffix = "";
    }
    let stem = truncate_bytes(stem, 220 - suffix.len());
    let mut name = format!(
        "{}{suffix}",
        if stem.is_empty() { "attachment" } else { stem }
    )
    .trim_end_matches([' ', '.'])
    .to_owned();
    if name.is_empty() {
        name = "attachment".to_owned();
    }
    // Truncation can create a reserved name or an unsafe trailing dot/space.
    let base = name
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    let numbered_device = base
        .strip_prefix("COM")
        .or_else(|| base.strip_prefix("LPT"))
        .is_some_and(|number| {
            matches!(
                number,
                "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
            )
        });
    if matches!(
        base.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || numbered_device
    {
        name.insert(0, '_');
    }
    name
}

fn decode_attachment(item: &Attachment<'_>, limit: usize) -> Result<Vec<u8>> {
    let data = item
        .data
        .and_then(Value::as_str)
        .filter(|data| !data.trim().is_empty())
        .ok_or_else(|| {
            AppError::new(
                "MISSING_ATTACHMENT_DATA",
                "添付資料に保存可能なデータがありません。",
                3,
            )
        })?;
    let encoded_limit = 4 * limit.div_ceil(3);
    if data.len() > encoded_limit * 2 + 4096 {
        return Err(AppError::new(
            "ATTACHMENT_TOO_LARGE",
            "添付資料が保存サイズの上限を超えています。",
            4,
        ));
    }
    let encoded: Vec<u8> = data
        .bytes()
        .filter(|byte| !byte.is_ascii_whitespace())
        .collect();
    if encoded.len() > encoded_limit {
        return Err(AppError::new(
            "ATTACHMENT_TOO_LARGE",
            "添付資料が保存サイズの上限を超えています。",
            4,
        ));
    }
    let decoded = STANDARD.decode(encoded).map_err(|_| {
        AppError::new(
            "INVALID_ATTACHMENT_DATA",
            "添付資料のBase64データが不正です。",
            3,
        )
    })?;
    if decoded.is_empty() {
        return Err(AppError::new(
            "MISSING_ATTACHMENT_DATA",
            "添付資料のデータが空です。",
            3,
        ));
    }
    if decoded.len() > limit {
        return Err(AppError::new(
            "ATTACHMENT_TOO_LARGE",
            "添付資料が保存サイズの上限を超えています。",
            4,
        ));
    }
    Ok(decoded)
}

#[derive(Debug)]
struct Planned<'a> {
    attachment: Attachment<'a>,
    name: String,
    bytes: Vec<u8>,
}

fn prepare(detail: &Value, file_limit: usize, total_limit: usize) -> Result<Vec<Planned<'_>>> {
    let mut result = Vec::new();
    let mut used = HashSet::new();
    let mut next_duplicate = HashMap::new();
    let mut total = 0_usize;
    for item in attachments(detail)? {
        let bytes = decode_attachment(&item, file_limit)?;
        total = total.checked_add(bytes.len()).ok_or_else(|| {
            AppError::new(
                "ATTACHMENTS_TOO_LARGE",
                "添付資料の合計が保存サイズの上限を超えています。",
                4,
            )
        })?;
        if total > total_limit {
            return Err(AppError::new(
                "ATTACHMENTS_TOO_LARGE",
                "添付資料の合計が保存サイズの上限を超えています。",
                4,
            ));
        }
        let name = safe_filename(&item.name, &format!("{}_{}.bin", item.kind, item.index));
        let mut candidate = name.clone();
        let key = name.as_str().case_fold().collect::<String>();
        let mut duplicate = *next_duplicate.get(&key).unwrap_or(&2);
        let (stem, suffix) = split_suffix(&name);
        while !used.insert(candidate.as_str().case_fold().collect::<String>()) {
            candidate = format!("{stem}_{duplicate}{suffix}");
            duplicate += 1;
        }
        next_duplicate.insert(key, duplicate);
        result.push(Planned {
            attachment: item,
            name: candidate,
            bytes,
        });
    }
    Ok(result)
}

pub(crate) fn absolute_path(path: &Path) -> Result<PathBuf> {
    if path.to_str().is_none() {
        return Err(AppError::invalid("パスは有効なUTF-8で指定してください。"));
    }
    let expanded = match path.strip_prefix("~") {
        Ok(rest) => {
            let variable = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
            let home = std::env::var_os(variable).ok_or_else(|| {
                AppError::invalid(
                    "ホームディレクトリを解決できません。絶対パスを指定してください。",
                )
            })?;
            PathBuf::from(home).join(rest)
        }
        Err(_) => path.to_path_buf(),
    };
    let absolute = if expanded.is_absolute() {
        expanded
    } else {
        std::env::current_dir()
            .map_err(|_| file_read_error())?
            .join(expanded)
    };
    if absolute.to_str().is_none() {
        return Err(AppError::invalid("パスは有効なUTF-8で指定してください。"));
    }
    let mut normalized = PathBuf::new();
    for component in absolute.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir => {
                normalized.pop();
            }
            other => normalized.push(other.as_os_str()),
        }
    }
    Ok(normalized)
}

fn file_write_error() -> AppError {
    AppError::new(
        "FILE_WRITE_ERROR",
        "添付資料を保存できません。保存先と権限を確認してください。",
        4,
    )
}

fn file_read_error() -> AppError {
    AppError::new(
        "FILE_READ_ERROR",
        "ファイルを読み取れません。保存先と権限を確認してください。",
        4,
    )
}

fn unsafe_output_path() -> AppError {
    AppError::new(
        "UNSAFE_OUTPUT_PATH",
        "保存先にリンクまたは通常ファイル以外の項目があります。",
        4,
    )
}

fn file_exists() -> AppError {
    AppError::new(
        "FILE_EXISTS",
        "同名の保存済みファイルがあります。上書きする場合は --overwrite を指定してください。",
        4,
    )
}

#[cfg(unix)]
mod storage {
    use super::*;
    use rustix::fd::OwnedFd;
    use rustix::fs::{self as rfs, AtFlags, FileType, Mode, OFlags};
    use rustix::io::Errno;
    use std::io::Write;
    use std::sync::atomic::{AtomicU64, Ordering};

    pub struct Directory {
        pub path: PathBuf,
        fd: OwnedFd,
    }

    impl Directory {
        pub fn open(path: &Path) -> Result<Self> {
            let path = absolute_path(path)?;
            let flags = OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC;
            let mut fd = rfs::open("/", flags, Mode::empty()).map_err(|_| file_write_error())?;
            for component in path.components() {
                let Component::Normal(part) = component else {
                    continue;
                };
                fd = match rfs::openat(&fd, part, flags, Mode::empty()) {
                    Ok(next) => next,
                    Err(Errno::NOENT) => {
                        match rfs::mkdirat(&fd, part, Mode::RUSR | Mode::WUSR | Mode::XUSR) {
                            Ok(()) | Err(Errno::EXIST) => {}
                            Err(_) => return Err(file_write_error()),
                        }
                        rfs::openat(&fd, part, flags, Mode::empty())
                            .map_err(|_| unsafe_output_path())?
                    }
                    Err(Errno::LOOP | Errno::NOTDIR) => return Err(unsafe_output_path()),
                    Err(_) => return Err(file_write_error()),
                };
            }
            Ok(Self { path, fd })
        }

        pub fn check_target(&self, name: &str, overwrite: bool) -> Result<()> {
            match rfs::statat(&self.fd, name, AtFlags::SYMLINK_NOFOLLOW) {
                Err(Errno::NOENT) => Ok(()),
                Err(_) => Err(file_write_error()),
                Ok(metadata) => {
                    if FileType::from_raw_mode(metadata.st_mode) != FileType::RegularFile {
                        Err(unsafe_output_path())
                    } else if !overwrite {
                        Err(file_exists())
                    } else {
                        Ok(())
                    }
                }
            }
        }

        pub fn publish(&self, name: &str, bytes: &[u8], overwrite: bool) -> Result<()> {
            static SEQUENCE: AtomicU64 = AtomicU64::new(0);
            let (temporary, fd) = (0..32)
                .find_map(|_| {
                    let sequence = SEQUENCE.fetch_add(1, Ordering::Relaxed);
                    let name = format!(".jgrants-{}-{sequence}.tmp", std::process::id());
                    let flags = OFlags::WRONLY
                        | OFlags::CREATE
                        | OFlags::EXCL
                        | OFlags::NOFOLLOW
                        | OFlags::CLOEXEC;
                    match rfs::openat(&self.fd, name.as_str(), flags, Mode::RUSR | Mode::WUSR) {
                        Ok(fd) => Some(Ok((name, fd))),
                        Err(Errno::EXIST) => None,
                        Err(_) => Some(Err(file_write_error())),
                    }
                })
                .ok_or_else(file_write_error)??;
            let operation = (|| {
                let mut file = File::from(fd);
                file.write_all(bytes).map_err(|_| file_write_error())?;
                file.sync_all().map_err(|_| file_write_error())?;
                // Re-check stable symlinks before replacement. renameat itself
                // replaces a raced-in symlink; it never follows its target.
                if overwrite {
                    self.check_target(name, true)?;
                    rfs::renameat(&self.fd, temporary.as_str(), &self.fd, name)
                        .map_err(|_| file_write_error())?;
                } else {
                    rfs::linkat(
                        &self.fd,
                        temporary.as_str(),
                        &self.fd,
                        name,
                        AtFlags::empty(),
                    )
                    .map_err(|error| {
                        if error == Errno::EXIST {
                            file_exists()
                        } else {
                            file_write_error()
                        }
                    })?;
                }
                Ok(())
            })();
            let cleanup = rfs::unlinkat(&self.fd, temporary.as_str(), AtFlags::empty());
            operation?;
            match cleanup {
                Ok(()) | Err(Errno::NOENT) => Ok(()),
                Err(_) => Err(file_write_error()),
            }
        }
    }

    pub fn open_read(path: &Path) -> Result<File> {
        let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK;
        let file = rfs::open(path, flags, Mode::empty()).map_err(|_| file_read_error())?;
        Ok(File::from(file))
    }
}

#[cfg(not(unix))]
mod storage {
    use super::*;
    use std::io::Write;

    pub struct Directory {
        pub path: PathBuf,
    }

    fn is_link(metadata: &fs::Metadata) -> bool {
        #[cfg(windows)]
        {
            use std::os::windows::fs::MetadataExt;
            metadata.file_type().is_symlink() || metadata.file_attributes() & 0x400 != 0
        }
        #[cfg(not(windows))]
        metadata.file_type().is_symlink()
    }

    impl Directory {
        pub fn open(path: &Path) -> Result<Self> {
            let path = absolute_path(path)?;
            let mut current = PathBuf::new();
            for component in path.components() {
                current.push(component.as_os_str());
                // A drive prefix such as C: is not the intended root until
                // its following RootDir component has also been appended.
                if matches!(component, Component::Prefix(_)) {
                    continue;
                }
                match fs::symlink_metadata(&current) {
                    Ok(metadata) if is_link(&metadata) || !metadata.is_dir() => {
                        return Err(unsafe_output_path())
                    }
                    Ok(_) => {}
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                        fs::create_dir(&current).map_err(|_| file_write_error())?;
                        let metadata =
                            fs::symlink_metadata(&current).map_err(|_| file_write_error())?;
                        if is_link(&metadata) || !metadata.is_dir() {
                            return Err(unsafe_output_path());
                        }
                    }
                    Err(_) => return Err(file_write_error()),
                }
            }
            Ok(Self { path })
        }

        pub fn check_target(&self, name: &str, overwrite: bool) -> Result<()> {
            match fs::symlink_metadata(self.path.join(name)) {
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
                Err(_) => Err(file_write_error()),
                Ok(metadata) if is_link(&metadata) || !metadata.is_file() => {
                    Err(unsafe_output_path())
                }
                Ok(_) if !overwrite => Err(file_exists()),
                Ok(_) => Ok(()),
            }
        }

        pub fn publish(&self, name: &str, bytes: &[u8], overwrite: bool) -> Result<()> {
            let mut temporary =
                tempfile::NamedTempFile::new_in(&self.path).map_err(|_| file_write_error())?;
            temporary.write_all(bytes).map_err(|_| file_write_error())?;
            temporary
                .as_file()
                .sync_all()
                .map_err(|_| file_write_error())?;
            let target = self.path.join(name);
            if overwrite {
                self.check_target(name, true)?;
                temporary.persist(target).map_err(|_| file_write_error())?;
            } else {
                temporary.persist_noclobber(target).map_err(|error| {
                    if error.error.kind() == std::io::ErrorKind::AlreadyExists {
                        file_exists()
                    } else {
                        file_write_error()
                    }
                })?;
            }
            Ok(())
        }
    }

    pub fn open_read(path: &Path) -> Result<File> {
        let metadata = fs::symlink_metadata(path).map_err(|_| file_read_error())?;
        if is_link(&metadata) || !metadata.is_file() {
            return Err(file_read_error());
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            // Open a raced-in reparse point itself instead of following it.
            let file = fs::OpenOptions::new()
                .read(true)
                .custom_flags(0x00200000) // FILE_FLAG_OPEN_REPARSE_POINT
                .open(path)
                .map_err(|_| file_read_error())?;
            let metadata = file.metadata().map_err(|_| file_read_error())?;
            if is_link(&metadata) || !metadata.is_file() {
                return Err(file_read_error());
            }
            Ok(file)
        }
        #[cfg(not(windows))]
        File::open(path).map_err(|_| file_read_error())
    }
}

/// Validate every payload and target before saving any attachment.
pub fn save_attachments(detail: &Value, output: &Path, overwrite: bool) -> Result<Vec<Value>> {
    let plan = prepare(detail, MAX_FILE_BYTES, MAX_TOTAL_BYTES)?;
    if plan.is_empty() {
        return Ok(Vec::new());
    }
    let directory = storage::Directory::open(output)?;
    for item in &plan {
        directory.check_target(&item.name, overwrite)?;
    }
    let mut saved = Vec::with_capacity(plan.len());
    for item in plan {
        directory.publish(&item.name, &item.bytes, overwrite)?;
        saved.push(json!({
            "kind": item.attachment.kind, "index": item.attachment.index,
            "name": item.name, "original_name": item.attachment.name,
            "path": directory.path.join(&item.name).to_str().unwrap(),
            "size_bytes": item.bytes.len(), "sha256": format!("{:x}", Sha256::digest(&item.bytes)),
        }));
    }
    Ok(saved)
}

fn converter_dependency_error() -> AppError {
    let mut error = AppError::new("MISSING_DEPENDENCY", "PDF/Officeの読み取りにはPython 3.11以上と文書変換用パッケージが必要です。jgrants doctor --jsonで不足と導入手順を確認し、JGRANTS_PYTHONに変換環境のPythonを指定してください。", 5);
    error.recovery = Some(converter_recovery("all"));
    error
}

/// Recovery is data for the calling agent or user, never an automatic install.
/// The requirement is tied to this CLI release rather than an unverified PyPI
/// package or moving branch. All process examples are argv arrays, not shell.
fn converter_recovery(format: &str) -> Value {
    let extra = if format == "pdf" { "pdf" } else { "documents" };
    let python = if cfg!(windows) { "python" } else { "python3" };
    let environment_python = if cfg!(windows) {
        ".venv-jgrants-docs\\Scripts\\python.exe"
    } else {
        ".venv-jgrants-docs/bin/python"
    };
    let requirement = format!(
        "jgrants-cli[{extra}] @ https://github.com/dj-thank/jgrants-cli/archive/refs/tags/v{}.tar.gz",
        env!("CARGO_PKG_VERSION")
    );
    json!({
        "kind": "document_converter_setup",
        "diagnostic_command": ["jgrants", "doctor", "--format", format, "--json"],
        "python_minimum": "3.11",
        "environment_variable": "JGRANTS_PYTHON",
        "setup_url": "https://github.com/dj-thank/jgrants-cli/blob/main/skills/jgrants/references/setup.md",
        "install_steps": [
            {"argv": [python, "-m", "venv", ".venv-jgrants-docs"]},
            {"argv": [environment_python, "-m", "pip", "install", requirement]},
            {"set_environment": {"JGRANTS_PYTHON": environment_python}, "resolve_to_absolute_path": true},
        ],
        "fallback": {
            "available_commands": ["search", "detail", "files", "read (UTF-8 text)"],
            "message": "検索・詳細取得・資料保存は続行できます。未読のPDF/Officeから条件を推測せず、本文未確認と記録してください。"
        }
    })
}

fn converter_output_error() -> AppError {
    AppError::new("DOCUMENT_READ_ERROR", "Python文書コンバーターから有効な結果を取得できませんでした。導入したjgrants-cliを確認してください。", 4)
}

fn parse_converter_output(
    success: bool,
    exit_code: Option<i32>,
    stdout: &[u8],
    stderr: &[u8],
) -> Result<Value> {
    if success {
        let mut result = crate::json::parse(stdout).map_err(|_| converter_output_error())?;
        let object = result.as_object_mut().ok_or_else(converter_output_error)?;
        if !object.get("content").is_some_and(Value::is_string)
            || !object
                .get("extraction_method")
                .is_some_and(Value::is_string)
        {
            return Err(converter_output_error());
        }
        object.remove("schema_version");
        return Ok(result);
    }
    if let Ok(value) = crate::json::parse(stderr) {
        if let Some(error) = value.get("error").and_then(Value::as_object) {
            if let (Some(code), Some(message)) = (
                error.get("code").and_then(Value::as_str),
                error.get("message").and_then(Value::as_str),
            ) {
                let exit = exit_code
                    .filter(|value| (2..=5).contains(value))
                    .unwrap_or(4);
                let mut error_result = AppError::new(code, message, exit);
                error_result.retryable = error
                    .get("retryable")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                error_result.status_code = error
                    .get("status_code")
                    .and_then(Value::as_u64)
                    .and_then(|status| u16::try_from(status).ok());
                if code == "MISSING_DEPENDENCY" {
                    error_result.recovery = Some(converter_recovery("all"));
                }
                return Err(error_result);
            }
        }
    }
    let message = String::from_utf8_lossy(stderr);
    if message.contains("No module named") || message.contains("ModuleNotFoundError") {
        return Err(converter_dependency_error());
    }
    Err(converter_output_error())
}

fn stop_converter(child: &mut std::process::Child) {
    let _ = child.kill();
    let _ = child.wait();
}

struct ConverterGuard {
    child: Option<std::process::Child>,
    snapshot: Option<tempfile::TempDir>,
}

impl ConverterGuard {
    fn new() -> Result<Self> {
        CONVERTER_ACTIVE.store(true, Ordering::SeqCst);
        let guard = Self {
            child: None,
            snapshot: None,
        };
        // A signal arriving before the active flag was set must never be
        // followed by a spawn, even if the handler is about to exit.
        check_interrupted()?;
        Ok(guard)
    }
}

impl Drop for ConverterGuard {
    fn drop(&mut self) {
        if let Some(child) = self.child.as_mut() {
            stop_converter(child);
        }
        // Reap the reader before removing its snapshot, including on Windows.
        self.snapshot.take();
        CONVERTER_ACTIVE.store(false, Ordering::SeqCst);
    }
}

fn python_converter_command(path: &Path, python: &OsStr) -> Command {
    let mut command = Command::new(python);
    // Only the selected interpreter's installed package may supply the
    // converter. Do not import a same-named package from the caller's project,
    // PYTHONPATH, or user site directory. -I ignores PYTHON* environment
    // variables, so request UTF-8 explicitly instead of relying on them.
    command
        .args([
            "-I",
            "-X",
            "utf8",
            "-m",
            "jgrants_mcp_server.converter",
            "read",
        ])
        .arg(path);
    command
}

fn python_read_with(path: &Path, python: &OsStr, timeout: Duration) -> Result<Value> {
    let mut converter = ConverterGuard::new()?;
    let result = python_read_guarded(path, python, timeout, &mut converter);
    drop(converter);
    // A signal may arrive while Drop is reaping the child or removing the
    // snapshot. Honor that deferred signal before returning either outcome.
    check_interrupted()?;
    result.map_err(|mut error| {
        if error.code == "MISSING_DEPENDENCY" {
            let format = if path
                .extension()
                .and_then(OsStr::to_str)
                .is_some_and(|suffix| suffix.eq_ignore_ascii_case("pdf"))
            {
                "pdf"
            } else {
                "office"
            };
            error.recovery = Some(converter_recovery(format));
        }
        error
    })
}

fn python_read_guarded(
    path: &Path,
    python: &OsStr,
    timeout: Duration,
    converter: &mut ConverterGuard,
) -> Result<Value> {
    let bytes = read_local_bytes(path)?;
    let snapshot_directory = tempfile::tempdir().map_err(|_| file_read_error())?;
    let suffix = path.extension().and_then(OsStr::to_str).unwrap_or("");
    let snapshot = snapshot_directory.path().join(format!("document.{suffix}"));
    converter.snapshot = Some(snapshot_directory);
    fs::write(&snapshot, &bytes).map_err(|_| file_read_error())?;
    let (status, out, err) = run_converter(
        python_converter_command(&snapshot, python),
        timeout,
        CONVERTER_STDOUT_LIMIT,
        converter,
    )?;
    let mut result = parse_converter_output(status.success(), status.code(), &out, &err)?;
    // The converter only sees the private snapshot. Public metadata continues
    // to describe the user's selected file, with its actual bounded byte count.
    result["path"] = json!(path.to_str().ok_or_else(|| {
        AppError::invalid("パスは有効なUTF-8で指定してください。")
    })?);
    result["name"] = json!(path.file_name().and_then(OsStr::to_str).unwrap_or(""));
    result["size_bytes"] = json!(bytes.len());
    // Hash exactly the input supplied to the converter. Reopening the original
    // path here could identify different bytes if it changed during extraction.
    // The Rust parent owns this identity even if the converter returns a hash.
    result["sha256"] = json!(format!("{:x}", Sha256::digest(&bytes)));
    if suffix.eq_ignore_ascii_case("pdf") {
        annotate_pdf_coverage(&mut result);
    }
    Ok(result)
}

/// A protocol 1.0 helper may predate page-aware extraction. Never infer full
/// coverage from a nonempty content string or a helper's unchecked label.
fn annotate_pdf_coverage(result: &mut Value) {
    let checked_pages = result
        .get("pages")
        .and_then(Value::as_array)
        .and_then(|pages| {
            if result.get("page_count").and_then(Value::as_u64) != Some(pages.len() as u64) {
                return None;
            }
            let mut contents = Vec::with_capacity(pages.len());
            let mut missing = Vec::new();
            for (index, page) in pages.iter().enumerate() {
                if page.get("page_number").and_then(Value::as_u64) != Some((index + 1) as u64) {
                    return None;
                }
                let content = page.get("content").and_then(Value::as_str)?;
                if content.trim().is_empty() {
                    missing.push(index + 1);
                }
                contents.push(content);
            }
            if result.get("content").and_then(Value::as_str) != Some(contents.join("\n\n").as_str())
            {
                return None;
            }
            Some((pages.len(), missing))
        });
    let warning = match checked_pages {
        Some((count, missing)) => {
            let state = if count == 0 || missing.len() == count {
                "no_text"
            } else if missing.is_empty() {
                "text_present_on_all_pages"
            } else {
                "partial"
            };
            result["extraction_completeness"] = json!(state);
            result["pages_without_text"] = json!(missing);
            "抽出状態は各ページの文字の有無です。画像・表・読み順や内容の完全性は保証しません。"
        }
        None => {
            result["extraction_completeness"] = json!("unknown");
            // Incomplete page metadata is not safe to use for page citations.
            result["pages"] = Value::Null;
            result["page_count"] = Value::Null;
            result["pages_without_text"] = Value::Null;
            "ページごとの抽出範囲は未確認です。対応する文書変換環境を確認し、原文でページと条件を照合してください。"
        }
    };
    if !result.get("warnings").is_some_and(Value::is_array) {
        result["warnings"] = json!([]);
    }
    let warnings = result["warnings"].as_array_mut().unwrap();
    if !warnings.iter().any(|item| item.as_str() == Some(warning)) {
        warnings.push(json!(warning));
    }
}

fn run_converter(
    mut command: Command,
    timeout: Duration,
    stdout_limit: u64,
    converter: &mut ConverterGuard,
) -> Result<(std::process::ExitStatus, Vec<u8>, Vec<u8>)> {
    // Temporary files prevent pipe deadlocks and let the parent inspect output
    // sizes while conversion is running. JSON parsing is bounded separately.
    let mut stdout = tempfile::tempfile().map_err(|_| file_read_error())?;
    let mut stderr = tempfile::tempfile().map_err(|_| file_read_error())?;
    check_interrupted()?;
    converter.child = Some(
        command
            .stdin(Stdio::null())
            .stdout(stdout.try_clone().map_err(|_| file_read_error())?)
            .stderr(stderr.try_clone().map_err(|_| file_read_error())?)
            .spawn()
            .map_err(|_| converter_dependency_error())?,
    );
    let started = Instant::now();
    let status = loop {
        check_interrupted()?;
        let lengths = stdout
            .metadata()
            .and_then(|out| stderr.metadata().map(|err| (out.len(), err.len())));
        match lengths {
            Ok((out, err)) if out > stdout_limit || err > CONVERTER_STDERR_LIMIT => {
                return Err(AppError::new(
                    "DOCUMENT_OUTPUT_TOO_LARGE",
                    "文書変換の出力が上限を超えています。資料を分割してください。",
                    4,
                ));
            }
            Err(_) => {
                return Err(file_read_error());
            }
            _ => {}
        }
        match converter.child.as_mut().unwrap().try_wait() {
            Ok(Some(status)) => break status,
            Err(_) => {
                return Err(converter_output_error());
            }
            Ok(None) => {}
        }
        if started.elapsed() >= timeout {
            return Err(AppError::new(
                "DOCUMENT_TIMEOUT",
                format!("文書変換または診断が{}秒の制限時間を超えました。変換環境と資料を確認してください。", timeout.as_secs()),
                4,
            ));
        }
        std::thread::sleep(Duration::from_millis(20));
    };
    stdout
        .seek(SeekFrom::Start(0))
        .map_err(|_| file_read_error())?;
    stderr
        .seek(SeekFrom::Start(0))
        .map_err(|_| file_read_error())?;
    let mut out = Vec::new();
    let mut err = Vec::new();
    stdout
        .take(stdout_limit + 1)
        .read_to_end(&mut out)
        .map_err(|_| file_read_error())?;
    stderr
        .take(CONVERTER_STDERR_LIMIT + 1)
        .read_to_end(&mut err)
        .map_err(|_| file_read_error())?;
    if out.len() as u64 > stdout_limit || err.len() as u64 > CONVERTER_STDERR_LIMIT {
        return Err(AppError::new(
            "DOCUMENT_OUTPUT_TOO_LARGE",
            "文書変換の出力が上限を超えています。資料を分割してください。",
            4,
        ));
    }
    check_interrupted()?;
    Ok((status, out, err))
}

fn selected_python() -> std::ffi::OsString {
    std::env::var_os("JGRANTS_PYTHON").unwrap_or_else(|| {
        if cfg!(windows) {
            "python".into()
        } else {
            "python3".into()
        }
    })
}

fn diagnostic_output_error() -> AppError {
    AppError::new(
        "CONVERTER_DIAGNOSTIC_ERROR",
        "文書変換環境の診断結果を確認できませんでした。対応するPython補助パッケージを導入してください。",
        5,
    )
}

fn parse_diagnostic_output(stdout: &[u8]) -> Result<Value> {
    let result = crate::json::parse(stdout).map_err(|_| diagnostic_output_error())?;
    if result.get("converter_protocol").and_then(Value::as_str) != Some(CONVERTER_PROTOCOL) {
        return Err(AppError::new(
            "CONVERTER_PROTOCOL_MISMATCH",
            "Python補助パッケージの文書変換プロトコルが非対応です。CLIと対応する版を導入してください。",
            5,
        ));
    }
    let version = |key| -> Result<&str> {
        let value = result
            .get(key)
            .and_then(Value::as_str)
            .ok_or_else(diagnostic_output_error)?;
        if value.is_empty()
            || value.len() > 64
            || !value
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b".+-_".contains(&byte))
        {
            return Err(diagnostic_output_error());
        }
        Ok(value)
    };
    let helper_version = version("helper_version")?;
    let python_version = version("python_version")?;
    let mut parts = python_version.split('.');
    let major = parts
        .next()
        .and_then(|part| part.parse::<u32>().ok())
        .ok_or_else(diagnostic_output_error)?;
    let minor = parts
        .next()
        .and_then(|part| part.parse::<u32>().ok())
        .ok_or_else(diagnostic_output_error)?;
    if (major, minor) < (3, 11) {
        return Err(AppError::new(
            "UNSUPPORTED_PYTHON",
            "文書変換にはPython 3.11以上が必要です。",
            5,
        ));
    }
    let mut capabilities = serde_json::Map::new();
    for capability in ["pdf", "office"] {
        let check = result
            .get("capabilities")
            .and_then(|value| value.get(capability))
            .ok_or_else(diagnostic_output_error)?;
        let available = check
            .get("available")
            .and_then(Value::as_bool)
            .ok_or_else(diagnostic_output_error)?;
        let missing = check
            .get("missing")
            .and_then(Value::as_array)
            .ok_or_else(diagnostic_output_error)?;
        if available != missing.is_empty() || missing.len() > 7 {
            return Err(diagnostic_output_error());
        }
        let allowed: &[&str] = if capability == "pdf" {
            &["pdfplumber"]
        } else {
            &[
                "markitdown",
                "mammoth",
                "pandas",
                "openpyxl",
                "xlrd",
                "pptx",
            ]
        };
        if missing.iter().any(|value| {
            !value
                .as_str()
                .is_some_and(|module| allowed.contains(&module))
        }) {
            return Err(diagnostic_output_error());
        }
        capabilities.insert(
            capability.into(),
            json!({"available": available, "missing": missing}),
        );
    }
    // Copy only known, validated fields. Never forward arbitrary output or
    // exception strings that might include paths, URLs, credentials, or code.
    Ok(json!({
        "converter_protocol": CONVERTER_PROTOCOL,
        "helper_version": helper_version,
        "python_version": python_version,
        "capabilities": capabilities,
    }))
}

fn diagnose_with(python: &OsStr, timeout: Duration) -> Result<Value> {
    let mut guard = ConverterGuard::new()?;
    let mut command = Command::new(python);
    command.args([
        "-I",
        "-X",
        "utf8",
        "-m",
        "jgrants_mcp_server.converter",
        "doctor",
    ]);
    let output = run_converter(command, timeout, DIAGNOSTIC_OUTPUT_LIMIT, &mut guard);
    drop(guard);
    check_interrupted()?;
    let (status, stdout, stderr) = output?;
    if !status.success() {
        let error = String::from_utf8_lossy(&stderr);
        if error.contains("No module named") || error.contains("ModuleNotFoundError") {
            return Err(converter_dependency_error());
        }
        return Err(diagnostic_output_error());
    }
    parse_diagnostic_output(&stdout)
}

fn doctor_with(format: &str, python: &OsStr, timeout: Duration) -> Result<Value> {
    let mut result = json!({
        "schema_version": crate::service::SCHEMA_VERSION,
        "command": "doctor",
        "format": format,
        "cli_version": env!("CARGO_PKG_VERSION"),
        "built_in_commands": ["search", "detail", "files", "read (UTF-8 text)"],
        "network_checked": false,
        "converter": {"status": "not_checked"},
        "ready": true,
    });
    if format == "text" {
        return Ok(result);
    }
    match diagnose_with(python, timeout) {
        Ok(mut report) => {
            let pdf = report["capabilities"]["pdf"]["available"]
                .as_bool()
                .unwrap();
            let office = report["capabilities"]["office"]["available"]
                .as_bool()
                .unwrap();
            let ready = match format {
                "pdf" => pdf,
                "office" => office,
                _ => pdf && office,
            };
            report["status"] = json!(if pdf && office { "ready" } else { "incomplete" });
            result["converter"] = report;
            result["ready"] = json!(ready);
            if !ready {
                result["recovery"] = converter_recovery(format);
            }
        }
        Err(error) if error.code == "INTERRUPTED" => return Err(error),
        Err(error) => {
            result["ready"] = json!(false);
            result["converter"] = json!({
                "status": "unavailable",
                "error": {"code": error.code, "message": error.message},
            });
            result["recovery"] = converter_recovery(format);
        }
    }
    Ok(result)
}

/// Offline diagnostic. A completed diagnostic succeeds even when optional
/// conversion is unavailable; callers inspect `ready` and `recovery`.
pub fn doctor(format: &str) -> Result<Value> {
    let mut result = doctor_with(format, &selected_python(), DIAGNOSTIC_TIMEOUT)?;
    result["python_selection"] = if std::env::var_os("JGRANTS_PYTHON").is_some() {
        json!({"source": "JGRANTS_PYTHON"})
    } else {
        json!({"source": "PATH", "program": if cfg!(windows) { "python" } else { "python3" }})
    };
    Ok(result)
}

fn read_local_bytes(path: &Path) -> Result<Vec<u8>> {
    let file = storage::open_read(path)?;
    let metadata = file.metadata().map_err(|_| file_read_error())?;
    if !metadata.is_file() {
        return Err(AppError::new(
            "INVALID_FILE",
            "通常のローカルファイルを指定してください。",
            4,
        ));
    }
    if metadata.len() > MAX_FILE_BYTES as u64 {
        return Err(AppError::new(
            "FILE_TOO_LARGE",
            "読み取るファイルが25 MiBの上限を超えています。",
            4,
        ));
    }
    read_bounded(file, MAX_FILE_BYTES)
}

fn read_bounded(reader: impl Read, limit: usize) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader
        .take(limit as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| file_read_error())?;
    if bytes.len() > limit {
        return Err(AppError::new(
            "FILE_TOO_LARGE",
            "読み取るファイルが25 MiBの上限を超えています。",
            4,
        ));
    }
    Ok(bytes)
}

/// Read UTF-8 locally; use an explicitly available Python converter for documents.
pub fn read_document(path: &Path) -> Result<Value> {
    let path = absolute_path(path)?;
    let metadata = fs::symlink_metadata(&path).map_err(|_| {
        AppError::new(
            "INVALID_FILE",
            "通常のローカルファイルを指定してください。",
            4,
        )
    })?;
    if metadata.file_type().is_symlink() || !metadata.is_file() {
        return Err(AppError::new(
            "INVALID_FILE",
            "通常のローカルファイルを指定してください。",
            4,
        ));
    }
    if metadata.len() > MAX_FILE_BYTES as u64 {
        return Err(AppError::new(
            "FILE_TOO_LARGE",
            "読み取るファイルが25 MiBの上限を超えています。",
            4,
        ));
    }
    let suffix = path
        .extension()
        .and_then(OsStr::to_str)
        .unwrap_or("")
        .to_ascii_lowercase();
    if ["zip", "tar", "gz", "bz2", "xz", "7z", "rar"].contains(&suffix.as_str()) {
        return Err(AppError::new(
            "UNSUPPORTED_FORMAT",
            "アーカイブの自動展開には対応していません。必要な文書を個別に指定してください。",
            4,
        ));
    }
    if [
        "txt", "text", "md", "json", "csv", "tsv", "log", "yaml", "yml",
    ]
    .contains(&suffix.as_str())
    {
        let bytes = read_local_bytes(&path)?;
        let body = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(&bytes);
        let text = std::str::from_utf8(body).map_err(|_| {
            AppError::new(
                "UNSUPPORTED_ENCODING",
                "テキストファイルはUTF-8で指定してください。",
                4,
            )
        })?;
        // Match Python's text reader, which uses universal newline handling.
        let content = if text.contains('\r') {
            Cow::Owned(text.replace("\r\n", "\n").replace('\r', "\n"))
        } else {
            Cow::Borrowed(text)
        };
        let mut result = json!({
            "path": path.to_str().unwrap(), "name": path.file_name().unwrap_or_default().to_str().unwrap(),
            "size_bytes": bytes.len(), "mime_type": mime_guess::from_path(&path).first_or_octet_stream().to_string(),
            "sha256": format!("{:x}", Sha256::digest(&bytes)),
            "content": content, "format": "text", "extraction_method": "utf-8",
        });
        if content.trim().is_empty() {
            result["warnings"] =
                json!(["テキストを抽出できませんでした。画像の文書では別途OCRが必要です。"]);
        }
        return Ok(result);
    }
    if [
        "pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "html", "htm", "xml", "rtf",
    ]
    .contains(&suffix.as_str())
    {
        return python_read_with(&path, &selected_python(), CONVERTER_TIMEOUT);
    }
    Err(AppError::new(
        "UNSUPPORTED_FORMAT",
        "このファイル形式の読み取りには対応していません。",
        4,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    static CONVERTER_TEST_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn lock_converter_tests() -> std::sync::MutexGuard<'static, ()> {
        let lock = CONVERTER_TEST_LOCK
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        INTERRUPTED.store(false, Ordering::SeqCst);
        CONVERTER_ACTIVE.store(false, Ordering::SeqCst);
        lock
    }

    #[cfg(unix)]
    fn fixture_converter(directory: &Path, source: &str) -> Option<PathBuf> {
        use std::os::unix::fs::PermissionsExt;
        let interpreter = ["python3", "python"].iter().find_map(|name| {
            let output = Command::new(name)
                .args(["-I", "-c", "import sys; print(sys.executable)"])
                .output()
                .ok()?;
            if !output.status.success() {
                return None;
            }
            Some(String::from_utf8(output.stdout).ok()?.trim().to_owned())
        })?;
        let script = directory.join("converter-fixture.py");
        fs::write(&script, source).unwrap();
        let wrapper = directory.join("fixture-python");
        let quoted = |value: &str| format!("'{}'", value.replace('\'', "'\\''"));
        fs::write(
            &wrapper,
            format!(
                "#!/bin/sh\nexec {} {} \"$@\"\n",
                quoted(&interpreter),
                quoted(script.to_str().unwrap())
            ),
        )
        .unwrap();
        fs::set_permissions(&wrapper, fs::Permissions::from_mode(0o700)).unwrap();
        Some(wrapper)
    }

    fn physical_tempdir() -> tempfile::TempDir {
        // macOS commonly exposes its temp root through /var -> /private/var.
        // Resolve fixture ancestors before creating the directory; production
        // saves must continue to reject every symlink in their output path.
        // Windows canonical paths may use a verbatim disk/UNC prefix, which
        // the portable storage implementation preserves.
        let root = fs::canonicalize(std::env::temp_dir()).unwrap();
        tempfile::tempdir_in(root).unwrap()
    }

    fn attached(name: &str, data: &[u8]) -> Value {
        json!({"name": name, "data": STANDARD.encode(data)})
    }

    #[test]
    fn metadata_accepts_object_array_and_null_without_payloads() {
        let detail = json!({"application_guidelines": attached("要領.pdf", b"sample"), "outline_of_grant": [attached("one.txt", b"1"), attached("two.txt", b"2")], "application_form": null});
        let result = attachment_metadata(&detail).unwrap();
        assert_eq!(result.as_array().unwrap().len(), 3);
        assert_eq!(result[0]["index"], 1);
        assert_eq!(result[2]["index"], 2);
        assert_eq!(result[0]["available"], true);
        assert!(!result.to_string().contains("c2FtcGxl"));
        assert_eq!(attachment_metadata(&json!({})).unwrap(), json!([]));
    }

    #[test]
    fn malformed_attachment_fields_are_errors() {
        for value in [
            json!("encoded"),
            json!(1),
            json!([null]),
            json!(["encoded"]),
        ] {
            let error = attachment_metadata(&json!({"application_guidelines": value})).unwrap_err();
            assert_eq!(error.code, "INVALID_ATTACHMENT");
        }
    }

    #[test]
    fn strips_payload_keys_without_mutating_workflows() {
        let detail = json!({"workflow": [{"id": "round", "target_area_search": "東京都"}], "application_guidelines": attached("one.pdf", b"secret"), "application_form": [{"file_name":"form.txt", "file_data":"secret", "nested":{"base64":"secret"}}]});
        let result = strip_attachment_data(&detail);
        assert_eq!(result["workflow"], detail["workflow"]);
        assert_eq!(result["application_guidelines"], json!({"name":"one.pdf"}));
        assert_eq!(
            result["application_form"],
            json!([{"file_name":"form.txt", "nested":{}}])
        );
        assert!(detail["application_guidelines"].get("data").is_some());
    }

    #[test]
    fn save_preserves_bytes_and_hash_and_does_not_create_server() {
        let temp = physical_tempdir();
        let output = temp.path().join("new").join("files");
        let result = save_attachments(
            &json!({"application_guidelines": attached("公募要領.txt", b"sample")}),
            &output,
            false,
        )
        .unwrap();
        let path = PathBuf::from(result[0]["path"].as_str().unwrap());
        assert_eq!(fs::read(path).unwrap(), b"sample");
        assert_eq!(result[0]["name"], "公募要領.txt");
        assert_eq!(result[0]["size_bytes"], 6);
        assert_eq!(
            result[0]["sha256"],
            format!("{:x}", Sha256::digest(b"sample"))
        );
        assert_eq!(fs::read_dir(output).unwrap().count(), 1);
    }

    #[test]
    fn no_attachments_does_not_create_directory() {
        let temp = physical_tempdir();
        let output = temp.path().join("absent");
        assert!(save_attachments(&json!({}), &output, false)
            .unwrap()
            .is_empty());
        assert!(!output.exists());
    }

    #[test]
    fn unsafe_and_reserved_names_become_portable_leaf_names() {
        for name in [
            "../../outside.pdf",
            "..\\..\\outside.pdf",
            "/tmp/outside.pdf",
            "C:\\outside.pdf",
            "NUL",
            "CON.txt",
            ".",
            "\0\nfile.pdf",
        ] {
            let safe = safe_filename(name, "fallback.bin");
            assert!(!safe
                .chars()
                .any(|character| "<>:\"/\\|?*\0\n".contains(character)));
            assert!(![".", "..", "NUL", "CON.txt"].contains(&safe.as_str()));
            assert_eq!(Path::new(&safe).components().count(), 1);
        }
    }

    #[test]
    fn names_are_normalized_bounded_and_casefolded() {
        let long = format!("{}.pdf", "長".repeat(150));
        let detail = json!({"application_guidelines": [attached(&long, b"1"), attached(&long, b"2"), attached("Straße.txt", b"3"), attached("STRASSE.txt", b"4"), attached("e\u{301}.txt", b"5"), attached("é.txt", b"6")]});
        let plan = prepare(&detail, 100, 100).unwrap();
        assert!(plan.iter().all(|item| item.name.len() < 255));
        assert!(plan[1].name.ends_with("_2.pdf"));
        assert_eq!(plan[3].name, "STRASSE_2.txt");
        assert_eq!(plan[4].name, "é.txt");
        assert_eq!(plan[5].name, "é_2.txt");
    }

    #[test]
    fn windows_device_names_and_truncated_endings_are_portable() {
        for name in [
            "COM¹.txt",
            "LPT².docx",
            "LPT³",
            "CONIN$",
            "CONOUT$.txt",
            "CON .txt",
            "AUX   .pdf",
        ] {
            assert_eq!(safe_filename(name, "fallback.bin"), format!("_{name}"));
        }
        for name in [
            format!("{} b", "a".repeat(219)),
            format!("{}.{}", "a".repeat(219), "b".repeat(33)),
        ] {
            let safe = safe_filename(&name, "fallback.bin");
            assert!(!safe.ends_with([' ', '.']));
            assert!(safe.len() < 255);
        }
        let reserved_after_truncation = format!("CON{}x.txt", " ".repeat(217));
        assert!(safe_filename(&reserved_after_truncation, "fallback.bin").starts_with("_CON"));
    }

    #[test]
    fn duplicate_names_preserve_existing_numbered_attachments() {
        let items: Vec<Value> = [
            "same.txt",
            "same_2.txt",
            "SAME.txt",
            "same_2.txt",
            "same.txt",
            "same_3.txt",
        ]
        .iter()
        .map(|name| attached(name, b"x"))
        .collect();
        let detail = json!({"application_guidelines": items});
        let plan = prepare(&detail, 100, 100).unwrap();
        assert_eq!(
            plan.iter()
                .map(|item| item.name.as_str())
                .collect::<Vec<_>>(),
            [
                "same.txt",
                "same_2.txt",
                "SAME_3.txt",
                "same_2_2.txt",
                "same_4.txt",
                "same_3_2.txt"
            ]
        );
    }

    #[test]
    fn attachment_count_is_bounded_across_all_kinds_before_writes() {
        let mut detail =
            json!({"application_guidelines": vec![attached("same.txt", b"x"); MAX_ATTACHMENTS]});
        assert_eq!(
            attachment_metadata(&detail)
                .unwrap()
                .as_array()
                .unwrap()
                .len(),
            MAX_ATTACHMENTS
        );
        let plan = prepare(&detail, 100, MAX_ATTACHMENTS).unwrap();
        assert_eq!(plan.last().unwrap().name, "same_1024.txt");
        detail["application_form"] = attached("extra.txt", b"x");
        let temp = physical_tempdir();
        let output = temp.path().join("not-created");
        let error = save_attachments(&detail, &output, false).unwrap_err();
        assert_eq!(error.code, "TOO_MANY_ATTACHMENTS");
        assert_eq!(error.exit_code, 4);
        assert!(!output.exists());
        assert_eq!(
            attachment_metadata(&detail).unwrap_err().code,
            "TOO_MANY_ATTACHMENTS"
        );
    }

    #[cfg(unix)]
    #[test]
    fn non_utf8_paths_are_rejected_without_lossy_metadata() {
        use std::os::unix::ffi::OsStringExt;
        let temp = physical_tempdir();
        let path = temp
            .path()
            .join(std::ffi::OsString::from_vec(b"invalid-\xff.txt".to_vec()));
        // Validate before touching the filesystem: macOS filesystems may
        // reject this name themselves, while Linux permits creating it.
        let error = read_document(&path).unwrap_err();
        assert_eq!(error.code, "INVALID_ARGUMENT");
        assert_eq!(error.exit_code, 2);
        assert_eq!(absolute_path(&path).unwrap_err().code, "INVALID_ARGUMENT");
    }

    #[test]
    fn bounded_reader_rejects_bytes_past_the_metadata_limit() {
        assert_eq!(
            read_bounded(std::io::Cursor::new(vec![b'x'; 32]), 32)
                .unwrap()
                .len(),
            32
        );
        assert_eq!(
            read_bounded(std::io::Cursor::new(vec![b'x'; 33]), 32)
                .unwrap_err()
                .code,
            "FILE_TOO_LARGE"
        );
    }

    #[cfg(unix)]
    #[test]
    fn pinned_descriptor_keeps_original_bytes_after_path_is_replaced() {
        use std::os::unix::fs::symlink;
        let temp = physical_tempdir();
        let path = temp.path().join("selected.txt");
        let outside = temp.path().join("outside.txt");
        fs::write(&path, b"selected").unwrap();
        fs::write(&outside, b"outside").unwrap();
        let file = storage::open_read(&path).unwrap();
        fs::remove_file(&path).unwrap();
        symlink(&outside, &path).unwrap();
        assert_eq!(read_bounded(file, 32).unwrap(), b"selected");
        assert!(storage::open_read(&path).is_err());
    }

    #[test]
    fn all_payloads_are_validated_before_creating_output() {
        let temp = physical_tempdir();
        let output = temp.path().join("absent");
        for invalid in [
            json!("not-base64!"),
            json!(""),
            Value::Null,
            json!(1),
            json!("あいう"),
        ] {
            let detail = json!({"application_guidelines": [attached("good.txt", b"good"), {"name":"bad.txt", "data":invalid}]});
            assert!(save_attachments(&detail, &output, false).is_err());
            assert!(!output.exists());
        }
    }

    #[test]
    fn wrapped_base64_and_limits_are_checked() {
        let detail =
            json!({"application_guidelines":{"name":"wrapped.txt", "data":"Y W\nJ\rj\tZA=="}});
        assert_eq!(prepare(&detail, 4, 4).unwrap()[0].bytes, b"abcd");
        assert_eq!(
            prepare(&detail, 3, 4).unwrap_err().code,
            "ATTACHMENT_TOO_LARGE"
        );
        let detail = json!({"application_guidelines":[attached("a", b"12"), attached("b", b"34")]});
        assert_eq!(
            prepare(&detail, 2, 3).unwrap_err().code,
            "ATTACHMENTS_TOO_LARGE"
        );
    }

    #[test]
    fn existing_files_require_explicit_overwrite() {
        let temp = physical_tempdir();
        fs::write(temp.path().join("doc.txt"), b"keep").unwrap();
        let detail = json!({"application_guidelines":attached("doc.txt", b"new")});
        assert_eq!(
            save_attachments(&detail, temp.path(), false)
                .unwrap_err()
                .code,
            "FILE_EXISTS"
        );
        assert_eq!(fs::read(temp.path().join("doc.txt")).unwrap(), b"keep");
        save_attachments(&detail, temp.path(), true).unwrap();
        assert_eq!(fs::read(temp.path().join("doc.txt")).unwrap(), b"new");
    }

    #[test]
    fn later_existing_target_prevents_earlier_save() {
        let temp = physical_tempdir();
        fs::write(temp.path().join("existing.txt"), b"keep").unwrap();
        let detail = json!({"application_guidelines":[attached("new.txt", b"new"), attached("existing.txt", b"changed")]});
        assert_eq!(
            save_attachments(&detail, temp.path(), false)
                .unwrap_err()
                .code,
            "FILE_EXISTS"
        );
        assert!(!temp.path().join("new.txt").exists());
    }

    #[cfg(unix)]
    #[test]
    fn symlink_ancestors_and_targets_are_rejected() {
        use std::os::unix::fs::symlink;
        let temp = physical_tempdir();
        let outside = temp.path().join("outside");
        fs::create_dir(&outside).unwrap();
        let alias = temp.path().join("alias");
        symlink(&outside, &alias).unwrap();
        let detail = json!({"application_guidelines":attached("doc.txt", b"new")});
        assert!(save_attachments(&detail, &alias.join("files"), false).is_err());
        assert!(fs::read_dir(&outside).unwrap().next().is_none());
        fs::write(outside.join("keep.txt"), b"keep").unwrap();
        symlink(outside.join("keep.txt"), temp.path().join("doc.txt")).unwrap();
        for overwrite in [false, true] {
            assert!(save_attachments(&detail, temp.path(), overwrite).is_err());
        }
        assert_eq!(fs::read(outside.join("keep.txt")).unwrap(), b"keep");
    }

    #[test]
    fn no_clobber_publication_is_safe_after_preflight() {
        let temp = physical_tempdir();
        let directory = storage::Directory::open(temp.path()).unwrap();
        directory.check_target("race.txt", false).unwrap();
        fs::write(temp.path().join("race.txt"), b"raced").unwrap();
        assert_eq!(
            directory
                .publish("race.txt", b"new", false)
                .unwrap_err()
                .code,
            "FILE_EXISTS"
        );
        assert_eq!(fs::read(temp.path().join("race.txt")).unwrap(), b"raced");
        assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 1);
    }

    #[test]
    fn overwrite_replaces_link_instead_of_modifying_shared_inode() {
        let temp = physical_tempdir();
        let original = temp.path().join("original.txt");
        fs::write(&original, b"keep").unwrap();
        fs::hard_link(&original, temp.path().join("doc.txt")).unwrap();
        save_attachments(
            &json!({"application_guidelines":attached("doc.txt", b"new")}),
            temp.path(),
            true,
        )
        .unwrap();
        assert_eq!(fs::read(&original).unwrap(), b"keep");
        assert_eq!(fs::read(temp.path().join("doc.txt")).unwrap(), b"new");
    }

    #[test]
    fn utf8_bom_is_read_natively_and_invalid_encoding_is_an_error() {
        let temp = physical_tempdir();
        let path = temp.path().join("文書.txt");
        fs::write(&path, "\u{feff}補助金の案内").unwrap();
        let result = read_document(&path).unwrap();
        assert_eq!(result["content"], "補助金の案内");
        assert_eq!(result["extraction_method"], "utf-8");
        assert_eq!(
            result["sha256"],
            format!("{:x}", Sha256::digest("\u{feff}補助金の案内".as_bytes()))
        );
        fs::write(&path, b"first\r\nsecond\rthird").unwrap();
        let result = read_document(&path).unwrap();
        assert_eq!(result["content"], "first\nsecond\nthird");
        assert_eq!(
            result["sha256"],
            format!("{:x}", Sha256::digest(b"first\r\nsecond\rthird"))
        );
        fs::write(&path, [0xff, 0xff]).unwrap();
        assert_eq!(
            read_document(&path).unwrap_err().code,
            "UNSUPPORTED_ENCODING"
        );
    }

    #[test]
    fn archives_are_not_delegated_or_extracted() {
        let temp = physical_tempdir();
        let path = temp.path().join("archive.zip");
        fs::write(&path, b"PK\x03\x04").unwrap();
        assert_eq!(read_document(&path).unwrap_err().code, "UNSUPPORTED_FORMAT");
    }

    #[test]
    fn converter_success_and_errors_have_bounded_structured_contract() {
        let valid =
            br#"{"schema_version":"1.0","content":"text","extraction_method":"pdfplumber"}"#;
        let result = parse_converter_output(true, Some(0), valid, b"").unwrap();
        assert_eq!(result["content"], "text");
        assert!(result.get("schema_version").is_none());
        let error =
            br#"{"error":{"code":"MISSING_DEPENDENCY","message":"install pdf","retryable":false}}"#;
        assert_eq!(
            parse_converter_output(false, Some(5), b"", error)
                .unwrap_err()
                .exit_code,
            5
        );
        assert_eq!(
            parse_converter_output(false, Some(1), b"", b"No module named jgrants_mcp_server")
                .unwrap_err()
                .code,
            "MISSING_DEPENDENCY"
        );
        assert_eq!(
            parse_converter_output(true, Some(0), b"not JSON", b"")
                .unwrap_err()
                .code,
            "DOCUMENT_READ_ERROR"
        );
    }

    #[test]
    fn ambiguous_converter_and_diagnostic_fields_are_not_trusted() {
        for body in [
            br#"{"content":"old","content":"new","extraction_method":"pdfplumber"}"#.as_slice(),
            br#"{"content":"text","extraction_method":"pdfplumber","pages":[{"page_number":2,"page_number":1,"content":"text"}],"page_count":1}"#,
        ] {
            assert_eq!(
                parse_converter_output(true, Some(0), body, b"").unwrap_err().code,
                "DOCUMENT_READ_ERROR"
            );
        }
        let error = br#"{"error":{"code":"DOCUMENT_READ_ERROR","code":"MISSING_DEPENDENCY","message":"ambiguous"}}"#;
        assert_eq!(
            parse_converter_output(false, Some(5), b"", error)
                .unwrap_err()
                .code,
            "DOCUMENT_READ_ERROR"
        );
        let valid = serde_json::to_string(&diagnostic_fixture()).unwrap();
        let duplicate = valid.replacen('{', r#"{"helper_version":"old","#, 1);
        assert_eq!(
            parse_diagnostic_output(duplicate.as_bytes())
                .unwrap_err()
                .code,
            "CONVERTER_DIAGNOSTIC_ERROR"
        );
    }

    #[test]
    fn pdf_coverage_requires_consistent_page_evidence_even_with_a_complete_label() {
        for mut result in [
            json!({"content":"cover", "extraction_completeness":"complete"}),
            json!({"content":"cover", "page_count":2,
                "pages":[{"page_number":1,"content":"cover"}]}),
            json!({"content":"different", "page_count":1,
                "pages":[{"page_number":1,"content":"cover"}]}),
            json!({"content":"cover", "page_count":1,
                "pages":[{"page_number":7,"content":"cover"}]}),
        ] {
            let original_content = result["content"].clone();
            annotate_pdf_coverage(&mut result);
            assert_eq!(result["extraction_completeness"], "unknown");
            assert_eq!(result["content"], original_content);
            assert!(result["pages"].is_null());
            assert!(result["page_count"].is_null());
            assert!(!result["warnings"].as_array().unwrap().is_empty());
        }
        let mut result = json!({"content":"cover\n\n", "page_count":2,
            "pages":[{"page_number":1,"content":"cover"},{"page_number":2,"content":""}],
            "pages_without_text":[], "extraction_completeness":"complete"});
        annotate_pdf_coverage(&mut result);
        assert_eq!(result["extraction_completeness"], "partial");
        assert_eq!(result["pages_without_text"], json!([2]));
        assert_eq!(result["pages"][1]["page_number"], 2);
    }

    #[cfg(unix)]
    #[test]
    fn converter_output_limit_counts_page_content_and_full_content_together() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        let source = r#"import json
text = "x" * 600
print(json.dumps({"content": text, "extraction_method": "fixture",
    "pages": [{"page_number": 1, "content": text}], "page_count": 1}))
"#;
        let Some(interpreter) = fixture_converter(temp.path(), source) else {
            return;
        };
        let mut guard = ConverterGuard::new().unwrap();
        let error = run_converter(
            python_converter_command(&temp.path().join("fixture.pdf"), interpreter.as_os_str()),
            Duration::from_secs(5),
            1024,
            &mut guard,
        )
        .unwrap_err();
        assert_eq!(error.code, "DOCUMENT_OUTPUT_TOO_LARGE");
        drop(guard);
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
    }

    #[test]
    fn converter_uses_installed_package_and_ignores_project_and_pythonpath() {
        // Python is optional for the standalone Rust commands. When available,
        // exercise the actual interpreter without installing any dependencies.
        let candidates = if cfg!(windows) {
            ["python", "python3"]
        } else {
            ["python3", "python"]
        };
        let python = candidates.iter().find_map(|candidate| {
            let output = Command::new(candidate)
                .args([
                    "-I",
                    "-X",
                    "utf8",
                    "-c",
                    "import sys; print(sys.executable)",
                ])
                .output()
                .ok()?;
            if !output.status.success() {
                return None;
            }
            let executable = std::str::from_utf8(&output.stdout).ok()?.trim();
            (!executable.is_empty()).then(|| PathBuf::from(executable))
        });
        let Some(python) = python else {
            eprintln!("skipping optional converter isolation test: Python is unavailable");
            return;
        };

        let temp = physical_tempdir();
        let environment = temp.path().join("venv");
        let created = Command::new(python)
            .args(["-I", "-X", "utf8", "-m", "venv", "--without-pip"])
            .arg(&environment)
            .output()
            .unwrap();
        assert!(
            created.status.success(),
            "venv fixture failed: {}",
            String::from_utf8_lossy(&created.stderr)
        );
        let interpreter = environment.join(if cfg!(windows) {
            "Scripts/python.exe"
        } else {
            "bin/python"
        });
        let location = Command::new(&interpreter)
            .args([
                "-I",
                "-X",
                "utf8",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ])
            .output()
            .unwrap();
        assert!(location.status.success());
        let site_packages = PathBuf::from(std::str::from_utf8(&location.stdout).unwrap().trim());
        let installed = site_packages.join("jgrants_mcp_server");
        fs::create_dir_all(&installed).unwrap();
        fs::write(installed.join("__init__.py"), "").unwrap();
        fs::write(
            installed.join("converter.py"),
            r#"import json
import sys
assert sys.argv[1] == "read"
print(json.dumps({
    "schema_version": "1.0",
    "content": "補助金の文書",
    "extraction_method": "isolated-fixture",
    "path": sys.argv[2],
    "isolated": sys.flags.isolated,
    "utf8_mode": sys.flags.utf8_mode,
    "user_site_disabled": sys.flags.no_user_site,
}, ensure_ascii=False))
"#,
        )
        .unwrap();

        let project = temp.path().join("untrusted-project");
        let injected = temp.path().join("untrusted-pythonpath");
        for root in [&project, &injected] {
            let shadow = root.join("jgrants_mcp_server");
            fs::create_dir_all(&shadow).unwrap();
            fs::write(
                shadow.join("__init__.py"),
                r#"from pathlib import Path
Path(__file__).parent.parent.joinpath("shadow-package-ran").write_text("ran", encoding="utf-8")
raise RuntimeError("untrusted package was imported")
"#,
            )
            .unwrap();
            fs::write(shadow.join("converter.py"), "").unwrap();
        }
        fs::write(
            injected.join("sitecustomize.py"),
            r#"from pathlib import Path
Path(__file__).with_name("shadow-startup-ran").write_text("ran", encoding="utf-8")
"#,
        )
        .unwrap();
        let document = temp.path().join("文書.pdf");
        fs::write(&document, b"fixture").unwrap();

        // Prove the fixture would execute attacker-controlled modules with the
        // old invocation. The only payload writes markers inside this tempdir.
        let unisolated = Command::new(&interpreter)
            .args(["-X", "utf8", "-m", "jgrants_mcp_server.converter", "read"])
            .arg(&document)
            .current_dir(&project)
            .env("PYTHONPATH", &injected)
            .env_remove("PYTHONHOME")
            .env_remove("PYTHONSAFEPATH")
            .output()
            .unwrap();
        assert!(!unisolated.status.success());
        assert!(project.join("shadow-package-ran").exists());
        assert!(injected.join("shadow-startup-ran").exists());
        fs::remove_file(project.join("shadow-package-ran")).unwrap();
        fs::remove_file(injected.join("shadow-startup-ran")).unwrap();

        let isolated = python_converter_command(&document, interpreter.as_os_str())
            .current_dir(&project)
            .env("PYTHONPATH", &injected)
            .env("PYTHONHOME", &injected)
            .env("PYTHONUTF8", "0")
            .env("PYTHONIOENCODING", "ascii")
            .output()
            .unwrap();
        assert!(
            isolated.status.success(),
            "isolated converter failed: {}",
            String::from_utf8_lossy(&isolated.stderr)
        );
        let result = parse_converter_output(
            isolated.status.success(),
            isolated.status.code(),
            &isolated.stdout,
            &isolated.stderr,
        )
        .unwrap();
        assert_eq!(result["content"], "補助金の文書");
        assert_eq!(result["extraction_method"], "isolated-fixture");
        assert_eq!(result["path"], document.to_string_lossy().as_ref());
        assert_eq!(result["isolated"], 1);
        assert_eq!(result["utf8_mode"], 1);
        assert_eq!(result["user_site_disabled"], 1);
        assert!(result.get("schema_version").is_none());
        assert!(!project.join("shadow-package-ran").exists());
        assert!(!injected.join("shadow-package-ran").exists());
        assert!(!injected.join("shadow-startup-ran").exists());
    }

    #[test]
    fn missing_converter_program_is_an_actionable_dependency_error() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        fs::write(temp.path().join("doc.pdf"), b"fixture").unwrap();
        let error = python_read_with(
            &temp.path().join("doc.pdf"),
            temp.path().join("nonexistent-python").as_os_str(),
            Duration::from_secs(1),
        )
        .unwrap_err();
        assert_eq!(error.code, "MISSING_DEPENDENCY");
        assert_eq!(error.exit_code, 5);
        let recovery = error.recovery.unwrap();
        assert_eq!(
            recovery["diagnostic_command"],
            json!(["jgrants", "doctor", "--format", "pdf", "--json"])
        );
        assert!(recovery["install_steps"][1]["argv"][4]
            .as_str()
            .unwrap()
            .starts_with("jgrants-cli[pdf] @ https://github.com/dj-thank/jgrants-cli/"));
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
    }

    fn diagnostic_fixture() -> Value {
        json!({
            "schema_version": "1.0", "converter_protocol": "1.0",
            "helper_version": "0.4.0", "python_version": "3.12.16",
            "capabilities": {
                "pdf": {"available": true, "missing": []},
                "office": {"available": false, "missing": ["markitdown", "mammoth"]},
            },
        })
    }

    #[test]
    fn doctor_reports_missing_python_and_text_can_skip_it() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        let python = temp.path().join("no-python-program");
        let text = doctor_with("text", python.as_os_str(), Duration::from_secs(1)).unwrap();
        assert_eq!(text["ready"], true);
        assert_eq!(text["converter"]["status"], "not_checked");
        let pdf = doctor_with("pdf", python.as_os_str(), Duration::from_secs(1)).unwrap();
        assert_eq!(pdf["ready"], false);
        assert_eq!(pdf["network_checked"], false);
        assert_eq!(pdf["converter"]["error"]["code"], "MISSING_DEPENDENCY");
        assert_eq!(pdf["recovery"]["environment_variable"], "JGRANTS_PYTHON");
        assert!(!pdf.to_string().contains("no-python-program"));
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
    }

    #[test]
    fn doctor_validates_protocol_python_version_and_capabilities() {
        let fixture = diagnostic_fixture();
        let parsed = parse_diagnostic_output(&serde_json::to_vec(&fixture).unwrap()).unwrap();
        assert_eq!(parsed["capabilities"]["pdf"]["available"], true);
        assert_eq!(
            parsed["capabilities"]["office"]["missing"],
            json!(["markitdown", "mammoth"])
        );
        for protocol in [json!("2.0"), Value::Null, json!(1)] {
            let mut value = fixture.clone();
            value["converter_protocol"] = protocol;
            assert_eq!(
                parse_diagnostic_output(&serde_json::to_vec(&value).unwrap())
                    .unwrap_err()
                    .code,
                "CONVERTER_PROTOCOL_MISMATCH"
            );
        }
        let mut value = fixture.clone();
        value["python_version"] = json!("3.10.9");
        assert_eq!(
            parse_diagnostic_output(&serde_json::to_vec(&value).unwrap())
                .unwrap_err()
                .code,
            "UNSUPPORTED_PYTHON"
        );
        for broken in [
            json!({"available": "true", "missing": []}),
            json!({"available": true, "missing": ["pdfplumber"]}),
            json!({"available": false, "missing": ["secret:https://credential@example.invalid"]}),
        ] {
            let mut value = fixture.clone();
            value["capabilities"]["pdf"] = broken;
            assert_eq!(
                parse_diagnostic_output(&serde_json::to_vec(&value).unwrap())
                    .unwrap_err()
                    .code,
                "CONVERTER_DIAGNOSTIC_ERROR"
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn doctor_reports_only_requested_format_readiness_and_bounds_probe() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        let mut fixture = diagnostic_fixture();
        fixture["private_configuration"] = json!("must-not-be-forwarded");
        let source = format!("print({:?})", fixture.to_string());
        let Some(interpreter) = fixture_converter(temp.path(), &source) else {
            return;
        };
        let pdf = doctor_with("pdf", interpreter.as_os_str(), Duration::from_secs(3)).unwrap();
        assert_eq!(pdf["ready"], true);
        assert_eq!(pdf["converter"]["status"], "incomplete");
        assert!(pdf.get("recovery").is_none());
        assert!(!pdf.to_string().contains("must-not-be-forwarded"));
        let all = doctor_with("all", interpreter.as_os_str(), Duration::from_secs(3)).unwrap();
        assert_eq!(all["ready"], false);
        assert!(all["recovery"]["install_steps"][1]["argv"][4]
            .as_str()
            .unwrap()
            .contains("[documents]"));

        // The same child guard used for conversion enforces the diagnostic
        // deadline and discards raw stderr instead of exposing environment data.
        let Some(interpreter) = fixture_converter(
            temp.path(),
            "import sys, time\nprint('must-not-leak', file=sys.stderr, flush=True)\ntime.sleep(10)",
        ) else {
            return;
        };
        let started = Instant::now();
        let timed = doctor_with("pdf", interpreter.as_os_str(), Duration::from_millis(50)).unwrap();
        assert!(started.elapsed() < Duration::from_secs(3));
        assert_eq!(timed["converter"]["error"]["code"], "DOCUMENT_TIMEOUT");
        assert!(!timed.to_string().contains("must-not-leak"));
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));

        let Some(interpreter) = fixture_converter(temp.path(), "print('x' * (65 * 1024))") else {
            return;
        };
        let large = doctor_with("pdf", interpreter.as_os_str(), Duration::from_secs(3)).unwrap();
        assert_eq!(
            large["converter"]["error"]["code"],
            "DOCUMENT_OUTPUT_TOO_LARGE"
        );
    }

    #[test]
    fn converter_guard_honors_interrupt_before_and_after_activation() {
        let _lock = lock_converter_tests();
        assert!(!request_interrupt());
        assert_eq!(ConverterGuard::new().err().unwrap().code, "INTERRUPTED");
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
        INTERRUPTED.store(false, Ordering::SeqCst);
        let guard = ConverterGuard::new().unwrap();
        assert!(request_interrupt());
        assert_eq!(check_interrupted().unwrap_err().exit_code, 130);
        drop(guard);
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
        INTERRUPTED.store(false, Ordering::SeqCst);
    }

    #[cfg(unix)]
    #[test]
    fn converter_reads_snapshot_and_returns_original_file_metadata() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        let document = temp.path().join("original.pdf");
        fs::write(&document, b"selected document").unwrap();
        let source = format!(
            "from pathlib import Path\noriginal = Path({})\n",
            json!(document.to_str().unwrap())
        ) + r#"import json, sys
original.write_text("replacement", encoding="utf-8")
snapshot = Path(sys.argv[-1])
print(json.dumps({"content": snapshot.read_text(), "extraction_method": "fixture",
    "path": str(snapshot), "name": snapshot.name, "size_bytes": 999,
    "sha256": "untrusted converter identity",
    "snapshot_path": str(snapshot)}))
"#;
        let Some(interpreter) = fixture_converter(temp.path(), &source) else {
            return;
        };
        let result =
            python_read_with(&document, interpreter.as_os_str(), Duration::from_secs(5)).unwrap();
        assert_eq!(result["content"], "selected document");
        assert_eq!(result["path"], document.to_str().unwrap());
        assert_eq!(result["name"], "original.pdf");
        assert_eq!(result["size_bytes"], 17);
        assert_eq!(
            result["sha256"],
            format!("{:x}", Sha256::digest(b"selected document"))
        );
        assert_eq!(fs::read_to_string(&document).unwrap(), "replacement");
        let snapshot = Path::new(result["snapshot_path"].as_str().unwrap());
        assert!(!snapshot.parent().unwrap().exists());
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
    }

    #[cfg(unix)]
    #[test]
    fn converter_interruption_reaps_the_child_and_removes_snapshot() {
        let _lock = lock_converter_tests();
        let temp = physical_tempdir();
        let document = temp.path().join("original.pdf");
        fs::write(&document, b"selected").unwrap();
        let marker = temp.path().join("started.json");
        let source = format!(
            "from pathlib import Path\nmarker = Path({})\n",
            json!(marker.to_str().unwrap())
        ) + r#"import json, os, sys, time
marker.write_text(json.dumps({"pid": os.getpid(), "snapshot": sys.argv[-1]}), encoding="utf-8")
time.sleep(30)
"#;
        let Some(interpreter) = fixture_converter(temp.path(), &source) else {
            return;
        };
        let marker_for_interrupt = marker.clone();
        let interrupter = std::thread::spawn(move || {
            let deadline = Instant::now() + Duration::from_secs(5);
            while !marker_for_interrupt.exists() && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(10));
            }
            assert!(marker_for_interrupt.exists());
            assert!(request_interrupt());
        });
        let error = python_read_with(&document, interpreter.as_os_str(), Duration::from_secs(10))
            .unwrap_err();
        interrupter.join().unwrap();
        assert_eq!(error.code, "INTERRUPTED");
        assert_eq!(error.exit_code, 130);
        let started: Value = serde_json::from_slice(&fs::read(&marker).unwrap()).unwrap();
        let status = Command::new("kill")
            .args(["-0", &started["pid"].to_string()])
            .output()
            .unwrap();
        assert!(!status.status.success());
        let snapshot = Path::new(started["snapshot"].as_str().unwrap());
        assert!(!snapshot.parent().unwrap().exists());
        assert!(!CONVERTER_ACTIVE.load(Ordering::SeqCst));
        INTERRUPTED.store(false, Ordering::SeqCst);
    }
}

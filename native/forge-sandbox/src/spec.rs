//! The launch contract (RFC-016): one JSON document per command.
//!
//! The Python core decides every mount, variable and namespace; this module
//! only parses and checks that decision. Unknown fields are refused, so a
//! newer core never runs with an older binary that would ignore a rule.

use serde::Deserialize;
use std::collections::BTreeMap;

pub const SPEC_VERSION: u32 = 1;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MountKind {
    RoBind,
    Bind,
    DevBind,
    Tmpfs,
    /// An empty read-only folder: it hides what is at the destination.
    RoTmpfs,
    Proc,
    Dev,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Mount {
    pub kind: MountKind,
    pub dest: String,
    #[serde(default)]
    pub source: Option<String>,
    /// The device and inode the source must have, when the caller knows them.
    #[serde(default)]
    pub source_id: Option<(u64, u64)>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Namespace {
    User,
    Net,
    Pid,
    Ipc,
    Uts,
    Cgroup,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LaunchSpec {
    pub version: u32,
    pub namespace_holder_pid: Option<i32>,
    pub unshare: Vec<Namespace>,
    pub disable_nested_userns: bool,
    pub mounts: Vec<Mount>,
    pub remount_root_ro: bool,
    pub chdir: String,
    /// The whole environment of the command; nothing is inherited.
    pub env: BTreeMap<String, String>,
    pub argv: Vec<String>,
    pub die_with_parent: bool,
    pub new_session: bool,
    pub drop_capabilities: bool,
}

fn check_path(what: &str, path: &str) -> Result<(), String> {
    if !path.starts_with('/') {
        return Err(format!("{what} must be an absolute path: {path:?}"));
    }
    if path.contains('\0') {
        return Err(format!("{what} contains a NUL byte"));
    }
    if path.split('/').any(|part| part == "..") {
        return Err(format!("{what} must not contain '..': {path:?}"));
    }
    Ok(())
}

impl LaunchSpec {
    /// Parse and validate a spec document.
    pub fn parse(bytes: &[u8]) -> Result<Self, String> {
        let spec: LaunchSpec =
            serde_json::from_slice(bytes).map_err(|e| format!("invalid launch spec: {e}"))?;
        spec.validate()?;
        Ok(spec)
    }

    fn validate(&self) -> Result<(), String> {
        if self.version != SPEC_VERSION {
            return Err(format!(
                "launch spec version {} is not supported (this binary reads {SPEC_VERSION})",
                self.version
            ));
        }
        if self.argv.is_empty() {
            return Err("launch spec has no command".into());
        }
        if !self.unshare.contains(&Namespace::User) {
            return Err("the sandbox needs its own user namespace".into());
        }
        if !self.drop_capabilities {
            return Err("keeping capabilities is not supported".into());
        }
        check_path("chdir", &self.chdir)?;
        if let Some(pid) = self.namespace_holder_pid {
            if pid <= 0 {
                return Err(format!("invalid namespace holder pid {pid}"));
            }
        }
        for mount in &self.mounts {
            check_path("mount destination", &mount.dest)?;
            if mount.dest == "/" {
                return Err("mounting over the sandbox root is not supported".into());
            }
            let needs_source = matches!(
                mount.kind,
                MountKind::RoBind | MountKind::Bind | MountKind::DevBind
            );
            match (&mount.source, needs_source) {
                (Some(source), true) => check_path("mount source", source)?,
                (None, false) => {}
                (None, true) => return Err(format!("mount at {} needs a source", mount.dest)),
                (Some(_), false) => return Err(format!("mount at {} takes no source", mount.dest)),
            }
        }
        for (key, value) in &self.env {
            if key.is_empty() || key.contains('=') || key.contains('\0') || value.contains('\0') {
                return Err(format!("invalid environment variable {key:?}"));
            }
        }
        if self.argv.iter().any(|a| a.contains('\0')) {
            return Err("command contains a NUL byte".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base() -> serde_json::Value {
        serde_json::json!({
            "version": 1,
            "namespace_holder_pid": null,
            "unshare": ["user", "pid", "ipc", "uts", "cgroup"],
            "disable_nested_userns": true,
            "mounts": [
                {"kind": "proc", "dest": "/proc"},
                {"kind": "ro_bind", "source": "/usr", "dest": "/usr"}
            ],
            "remount_root_ro": true,
            "chdir": "/workspace",
            "env": {"PATH": "/usr/bin"},
            "argv": ["/bin/sh", "-c", "true"],
            "die_with_parent": true,
            "new_session": true,
            "drop_capabilities": true
        })
    }

    fn parse(v: &serde_json::Value) -> Result<LaunchSpec, String> {
        LaunchSpec::parse(v.to_string().as_bytes())
    }

    #[test]
    fn accepts_a_valid_spec() {
        let spec = parse(&base()).unwrap();
        assert_eq!(spec.mounts.len(), 2);
        assert_eq!(spec.mounts[1].kind, MountKind::RoBind);
    }

    #[test]
    fn refuses_unknown_fields() {
        let mut v = base();
        v["allow_everything"] = true.into();
        assert!(parse(&v).unwrap_err().contains("unknown field"));
        let mut v = base();
        v["mounts"][0]["options"] = "rw".into();
        assert!(parse(&v).is_err());
    }

    #[test]
    fn refuses_other_versions() {
        let mut v = base();
        v["version"] = 2.into();
        assert!(parse(&v).unwrap_err().contains("not supported"));
    }

    #[test]
    fn refuses_relative_and_parent_paths() {
        for (field, value) in [
            ("dest", "usr"),
            ("dest", "/a/../etc"),
            ("source", "relative"),
        ] {
            let mut v = base();
            v["mounts"][1][field] = value.into();
            assert!(parse(&v).is_err(), "{field}={value}");
        }
        let mut v = base();
        v["chdir"] = "workspace".into();
        assert!(parse(&v).is_err());
    }

    #[test]
    fn refuses_bad_sources() {
        let mut v = base();
        v["mounts"][0]["source"] = "/proc".into();
        assert!(parse(&v).unwrap_err().contains("takes no source"));
        let mut v = base();
        v["mounts"][1].as_object_mut().unwrap().remove("source");
        assert!(parse(&v).unwrap_err().contains("needs a source"));
    }

    #[test]
    fn refuses_weaker_sandboxes() {
        let mut v = base();
        v["unshare"] = serde_json::json!(["pid"]);
        assert!(parse(&v).is_err());
        let mut v = base();
        v["drop_capabilities"] = false.into();
        assert!(parse(&v).is_err());
        let mut v = base();
        v["mounts"][1]["dest"] = "/".into();
        assert!(parse(&v).is_err());
    }

    #[test]
    fn refuses_bad_environment_and_argv() {
        let mut v = base();
        v["env"]["A=B"] = "x".into();
        assert!(parse(&v).is_err());
        let mut v = base();
        v["argv"] = serde_json::json!([]);
        assert!(parse(&v).is_err());
        let mut v = base();
        v["argv"] = serde_json::json!(["/bin/sh\u{0}"]);
        assert!(parse(&v).is_err());
    }
}

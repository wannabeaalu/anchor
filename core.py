"""Core registry, state, config, port, and process logic for anchor (Windows-only, stdlib)."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
import tomllib
from typing import Any

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.toml"
VALID_THEME_NAMES: tuple[str, ...] = (
    "warm-mocha",
    "catppuccin-mocha",
    "gruvbox-dark",
    "rose-pine",
    "nord",
)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
MAX_LOG_BYTES = 2_000_000
START_TIMEOUT_SECONDS = 60.0


class ConfigError(ValueError):
    """Raised when config.toml is missing, malformed, or invalid."""


class RegistryError(ValueError):
    """Raised when registry.json or a project/service definition is invalid."""


@dataclass(frozen=True)
class UiConfig:
    theme: str = "warm-mocha"


@dataclass(frozen=True)
class AppConfig:
    ui: UiConfig = UiConfig()


@dataclass(frozen=True)
class ServiceConfig:
    name: str
    cwd: str
    command: str
    port: int


@dataclass(frozen=True)
class ProjectConfig:
    name: str
    path: str
    services: tuple[ServiceConfig, ...]


@dataclass(frozen=True)
class PortRow:
    port: int
    project: str
    service: str
    pid: int | None
    exe: str
    status: str  # "free", "held by anchor", "held by other"
    note: str = ""


def ensure_windows() -> None:
    if os.name != "nt":
        raise RuntimeError("anchor supports Windows only.")


def get_anchor_dir(base_dir: Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    profile = os.environ.get("USERPROFILE")
    home = Path(profile) if profile else Path.home()
    return home / ".anchor"


def registry_path(anchor_dir: Path | None = None) -> Path:
    return get_anchor_dir(anchor_dir) / "registry.json"


def state_path(anchor_dir: Path | None = None) -> Path:
    return get_anchor_dir(anchor_dir) / "state.json"


def log_path(project_name: str, service_name: str, anchor_dir: Path | None = None) -> Path:
    return get_anchor_dir(anchor_dir) / "logs" / project_name / f"{service_name}.log"


# ---------- config.toml ----------


def validate_config_dict(raw: dict[str, Any]) -> AppConfig:
    ui_raw = raw.get("ui")
    if not isinstance(ui_raw, dict):
        raise ConfigError("config.toml: missing or invalid [ui] section.")
    theme = ui_raw.get("theme")
    if not isinstance(theme, str) or not theme.strip():
        raise ConfigError("config.toml: [ui].theme must be a non-empty string.")
    theme = theme.strip()
    if theme not in VALID_THEME_NAMES:
        raise ConfigError(
            f"config.toml: [ui].theme {theme!r} is invalid; expected one of: "
            f"{', '.join(VALID_THEME_NAMES)}."
        )
    return AppConfig(ui=UiConfig(theme=theme))


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Load and validate config.toml."""
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Unable to read config file '{config_path}': {exc}") from exc

    try:
        raw = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid TOML in '{config_path}': {exc}") from exc

    return validate_config_dict(raw)


def _save_toml_key(
    section: str, key: str, value_literal: str, config_path: Path = DEFAULT_CONFIG_PATH
) -> None:
    """Update `[section].key` in config.toml while preserving comments and formatting."""
    text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    lines = text.splitlines(keepends=True)
    in_section = False
    replaced = False
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = stripped == f"[{section}]"
            continue
        if in_section and key_re.match(line):
            newline = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            lines[idx] = f"{key} = {value_literal}{newline}"
            replaced = True
            break

    if not replaced:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        lines.append(f"{sep}[{section}]\n{key} = {value_literal}\n")

    config_path.write_text("".join(lines), encoding="utf-8")


def save_theme(theme_name: str, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Persist [ui].theme in config.toml while preserving comments."""
    if theme_name not in VALID_THEME_NAMES:
        raise ConfigError(
            f"Invalid theme {theme_name!r}; expected one of: {', '.join(VALID_THEME_NAMES)}."
        )
    _save_toml_key("ui", "theme", f'"{theme_name}"', config_path=config_path)


# ---------- registry.json ----------


def _validate_safe_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryError(f"{label} must be a non-empty string.")
    name = value.strip()
    if any(sep in name for sep in ("/", "\\", "\x00")) or name in (".", "..") or ".." in name:
        raise RegistryError(f"{label} {name!r} contains invalid path characters.")
    if re.search(r'[<>:"|?*]', name):
        raise RegistryError(f"{label} {name!r} contains characters invalid on Windows.")
    return name


def validate_port(value: Any, label: str = "port") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RegistryError(f"{label} must be an integer between 1 and 65535.")
    if not (1 <= value <= 65535):
        raise RegistryError(f"{label} {value} out of range (1-65535).")
    return value


def validate_service_dict(raw: Any, index: int, project_name: str) -> ServiceConfig:
    if not isinstance(raw, dict):
        raise RegistryError(f"Project '{project_name}' service #{index + 1} must be an object.")
    name = _validate_safe_name(raw.get("name"), f"Project '{project_name}' service #{index + 1} name")
    cwd_raw = raw.get("cwd", ".")
    if not isinstance(cwd_raw, str) or not cwd_raw.strip():
        raise RegistryError(f"Service '{project_name}/{name}' cwd must be a non-empty string.")
    cwd = cwd_raw.strip()
    if Path(cwd).is_absolute():
        raise RegistryError(f"Service '{project_name}/{name}' cwd must be relative to project path.")
    cmd = raw.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise RegistryError(f"Service '{project_name}/{name}' command must be a non-empty string.")
    port = validate_port(raw.get("port"), label=f"Service '{project_name}/{name}' port")
    return ServiceConfig(name=name, cwd=cwd, command=cmd.strip(), port=port)


def validate_project_dict(raw: Any, index: int) -> ProjectConfig:
    if not isinstance(raw, dict):
        raise RegistryError(f"Project #{index + 1} must be an object.")
    name = _validate_safe_name(raw.get("name"), f"Project #{index + 1} name")
    path_raw = raw.get("path")
    if not isinstance(path_raw, str) or not path_raw.strip():
        raise RegistryError(f"Project '{name}' path must be a non-empty string.")
    services_raw = raw.get("services")
    if not isinstance(services_raw, list) or not services_raw:
        raise RegistryError(f"Project '{name}' must define at least one service.")

    seen_svc: set[str] = set()
    services: list[ServiceConfig] = []
    for svc_idx, svc_raw in enumerate(services_raw):
        svc = validate_service_dict(svc_raw, svc_idx, name)
        key = svc.name.lower()
        if key in seen_svc:
            raise RegistryError(f"Project '{name}' has duplicate service name '{svc.name}'.")
        seen_svc.add(key)
        services.append(svc)

    return ProjectConfig(name=name, path=path_raw.strip(), services=tuple(services))


def load_registry(anchor_dir: Path | None = None) -> list[ProjectConfig]:
    """Load and validate registry.json. Returns [] if the file does not exist yet."""
    path = registry_path(anchor_dir)
    if not path.exists():
        return []
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryError(f"Unable to read '{path}': {exc}") from exc

    if isinstance(data, dict):
        items = data.get("projects")
        if not isinstance(items, list):
            raise RegistryError(f"'{path}': expected 'projects' to be a list.")
    elif isinstance(data, list):
        items = data
    else:
        raise RegistryError(f"'{path}': expected JSON object with 'projects' list.")

    seen_proj: set[str] = set()
    projects: list[ProjectConfig] = []
    for idx, item in enumerate(items):
        proj = validate_project_dict(item, idx)
        key = proj.name.lower()
        if key in seen_proj:
            raise RegistryError(f"Duplicate project name '{proj.name}' in '{path}'.")
        seen_proj.add(key)
        projects.append(proj)
    return projects


def save_registry(projects: list[ProjectConfig], anchor_dir: Path | None = None) -> None:
    path = registry_path(anchor_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "projects": [
            {
                "name": p.name,
                "path": p.path,
                "services": [
                    {
                        "name": s.name,
                        "cwd": s.cwd,
                        "command": s.command,
                        "port": s.port,
                    }
                    for s in p.services
                ],
            }
            for p in projects
        ]
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def add_project(
    project: ProjectConfig,
    anchor_dir: Path | None = None,
    *,
    validate_path: bool = True,
) -> list[ProjectConfig]:
    """Validate and append a project to registry.json."""
    validated = validate_project_dict(
        {
            "name": project.name,
            "path": project.path,
            "services": [
                {"name": s.name, "cwd": s.cwd, "command": s.command, "port": s.port}
                for s in project.services
            ],
        },
        0,
    )
    if validate_path and not Path(validated.path).is_dir():
        raise RegistryError(f"Project folder does not exist: '{validated.path}'")

    projects = load_registry(anchor_dir)
    if any(p.name.lower() == validated.name.lower() for p in projects):
        raise RegistryError(f"Project '{validated.name}' already exists.")
    projects.append(validated)
    save_registry(projects, anchor_dir)
    return projects


def delete_project(project_name: str, anchor_dir: Path | None = None) -> list[ProjectConfig]:
    """Delete a project by name from registry.json."""
    projects = load_registry(anchor_dir)
    remaining = [p for p in projects if p.name.lower() != project_name.lower()]
    if len(remaining) == len(projects):
        raise RegistryError(f"Project '{project_name}' not found.")
    save_registry(remaining, anchor_dir)
    return remaining


# ---------- state.json ----------


def _empty_state() -> dict[str, Any]:
    return {"projects": {}, "last_action": None}


def load_state(anchor_dir: Path | None = None) -> dict[str, Any]:
    path = state_path(anchor_dir)
    if not path.exists():
        return _empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("projects"), dict):
            data.setdefault("last_action", None)
            return data
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        pass
    return _empty_state()


def save_state(state: dict[str, Any], anchor_dir: Path | None = None) -> None:
    path = state_path(anchor_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def record_service_state(
    project_name: str,
    service_name: str,
    *,
    pid: int,
    port: int,
    preferred_port: int,
    anchor_dir: Path | None = None,
) -> None:
    state = load_state(anchor_dir)
    projects_map = state.setdefault("projects", {})
    proj_entry = projects_map.setdefault(project_name, {"services": {}})
    services_map = proj_entry.setdefault("services", {})
    services_map[service_name] = {
        "pid": pid,
        "port": port,
        "preferred_port": preferred_port,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_state(state, anchor_dir)


def clear_project_state(project_name: str, anchor_dir: Path | None = None) -> None:
    state = load_state(anchor_dir)
    projects_map = state.get("projects", {})
    if project_name in projects_map:
        projects_map[project_name] = {"services": {}}
        save_state(state, anchor_dir)


def set_last_action(
    project_name: str,
    action: str,
    message: str,
    anchor_dir: Path | None = None,
) -> None:
    state = load_state(anchor_dir)
    state["last_action"] = {
        "project": project_name,
        "action": action,
        "message": message,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    save_state(state, anchor_dir)


def get_project_recorded_services(
    project_name: str, anchor_dir: Path | None = None
) -> dict[str, dict[str, Any]]:
    state = load_state(anchor_dir)
    proj_entry = state.get("projects", {}).get(project_name, {})
    services = proj_entry.get("services", {})
    return services if isinstance(services, dict) else {}


# ---------- Windows processes and ports ----------


class _ProcEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def proc_table() -> dict[int, tuple[int, str]]:
    """Return {pid: (parent_pid, exe_name)} via Win32 Toolhelp snapshot."""
    if os.name != "nt":
        return {}
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry = _ProcEntry()
    entry.dwSize = ctypes.sizeof(entry)
    table: dict[int, tuple[int, str]] = {}
    try:
        more = k32.Process32FirstW(snap, ctypes.byref(entry))
        while more:
            table[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            more = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return table


def parse_netstat_listeners(output: str) -> dict[int, int]:
    """Parse `netstat -ano` output into {listening_tcp_port: pid}."""
    result: dict[int, int] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper().startswith("TCP") and parts[3].upper() == "LISTENING":
            try:
                port = int(parts[1].rsplit(":", 1)[1])
                pid = int(parts[4])
            except ValueError:
                continue
            if port not in result or result[port] == 0:
                result[port] = pid
    return result


def listeners() -> dict[int, int]:
    """Return {listening_tcp_port: owning_pid} using `netstat -ano`."""
    out = subprocess.run(
        ["netstat", "-ano"],
        capture_output=True,
        text=True,
        creationflags=NO_WINDOW,
    ).stdout
    return parse_netstat_listeners(out)


def is_pid_or_descendant(
    candidate_pid: int, root_pid: int, table: dict[int, tuple[int, str]]
) -> bool:
    """True if candidate_pid equals root_pid or descends from root_pid in proc_table."""
    if candidate_pid == root_pid:
        return True
    cur = candidate_pid
    visited: set[int] = set()
    while cur and cur not in visited:
        visited.add(cur)
        info = table.get(cur)
        if info is None:
            return False
        parent_pid = info[0]
        if parent_pid == root_pid:
            return True
        if parent_pid == cur:
            return False
        cur = parent_pid
    return False


def is_port_free(port: int, ls: dict[int, int], *, check_socket: bool = True) -> bool:
    if port in ls:
        return False
    if not check_socket:
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def pick_next_free_port(
    preferred: int,
    taken: set[int],
    ls: dict[int, int],
    *,
    check_socket: bool = True,
) -> tuple[int, bool]:
    """Return (final_port, was_bumped) starting at preferred, never killing anything."""
    for port in range(preferred, 65536):
        if port not in taken and is_port_free(port, ls, check_socket=check_socket):
            taken.add(port)
            return port, (port != preferred)
    raise RuntimeError(f"No free port found at or above {preferred}.")


def kill_process_tree(pid: int) -> subprocess.CompletedProcess[str]:
    """Terminate a process tree using taskkill /PID <pid> /T /F."""
    return subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        text=True,
        creationflags=NO_WINDOW,
    )


def wait_port_released(port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port not in listeners():
            return True
        time.sleep(0.25)
    return port not in listeners()


# ---------- port inspection & conflicts ----------


def find_duplicate_preferred_ports(
    projects: list[ProjectConfig],
) -> dict[int, list[tuple[str, str]]]:
    """Return {port: [(project, service), ...]} where 2+ services prefer the same port."""
    by_port: dict[int, list[tuple[str, str]]] = {}
    for proj in projects:
        for svc in proj.services:
            by_port.setdefault(svc.port, []).append((proj.name, svc.name))
    return {port: owners for port, owners in by_port.items() if len(owners) > 1}


def _find_anchor_owner(
    port: int,
    listener_pid: int,
    state: dict[str, Any],
    table: dict[int, tuple[int, str]],
) -> tuple[str, str, int] | None:
    projects_map = state.get("projects", {})
    if not isinstance(projects_map, dict):
        return None
    for proj_name, proj_entry in projects_map.items():
        if not isinstance(proj_entry, dict):
            continue
        services = proj_entry.get("services", {})
        if not isinstance(services, dict):
            continue
        for svc_name, rec in services.items():
            if not isinstance(rec, dict):
                continue
            rec_pid = rec.get("pid")
            if isinstance(rec_pid, int) and (
                is_pid_or_descendant(listener_pid, rec_pid, table)
                or (rec.get("port") == port and rec_pid in table and listener_pid == rec_pid)
            ):
                return proj_name, svc_name, rec_pid
    return None


def inspect_all_ports(
    projects: list[ProjectConfig],
    anchor_dir: Path | None = None,
    *,
    ls: dict[int, int] | None = None,
    table: dict[int, tuple[int, str]] | None = None,
) -> list[PortRow]:
    """Build port status rows across all projects."""
    ls = listeners() if ls is None else ls
    table = proc_table() if table is None else table
    state = load_state(anchor_dir)
    rows: list[PortRow] = []

    def make_row(port: int, proj_name: str, svc_name: str, note: str) -> PortRow:
        owner_pid = ls.get(port)
        if owner_pid is None:
            return PortRow(
                port=port,
                project=proj_name,
                service=svc_name,
                pid=None,
                exe="-",
                status="free",
                note=note,
            )
        exe = table.get(owner_pid, (0, "unknown"))[1]
        anchor_owner = _find_anchor_owner(port, owner_pid, state, table)
        if anchor_owner is not None:
            return PortRow(
                port=port,
                project=proj_name,
                service=svc_name,
                pid=owner_pid,
                exe=exe,
                status="held by anchor",
                note=note,
            )
        return PortRow(
            port=port,
            project=proj_name,
            service=svc_name,
            pid=owner_pid,
            exe=exe,
            status="held by other",
            note=note,
        )

    for proj in projects:
        proj_recs = state.get("projects", {}).get(proj.name, {}).get("services", {})
        for svc in proj.services:
            rows.append(make_row(svc.port, proj.name, svc.name, "preferred"))
            rec = proj_recs.get(svc.name) if isinstance(proj_recs, dict) else None
            if isinstance(rec, dict):
                active_port = rec.get("port")
                rec_pid = rec.get("pid")
                if (
                    isinstance(active_port, int)
                    and active_port != svc.port
                    and isinstance(rec_pid, int)
                    and rec_pid in table
                ):
                    rows.append(
                        make_row(active_port, proj.name, svc.name, f"active (pref {svc.port})")
                    )
    return rows


def clear_foreign_port(
    port: int,
    anchor_dir: Path | None = None,
    *,
    ls: dict[int, int] | None = None,
) -> tuple[bool, str]:
    """Explicitly kill the process holding `port` (used only by Ports screen Clear Port)."""
    current_ls = listeners() if ls is None else ls
    pid = current_ls.get(port)
    if pid is None:
        return True, f"Port {port} is already free."
    kill_process_tree(pid)
    if ls is None:
        wait_port_released(port, timeout=4.0)
    set_last_action("-", "clear_port", f"Cleared port {port} (PID {pid})", anchor_dir)
    return True, f"Killed PID {pid} holding port {port}."


# ---------- runtime status, start, stop, logs ----------


def get_project_runtime_status(
    project: ProjectConfig,
    anchor_dir: Path | None = None,
    *,
    ls: dict[int, int] | None = None,
    table: dict[int, tuple[int, str]] | None = None,
) -> list[dict[str, Any]]:
    ls = listeners() if ls is None else ls
    table = proc_table() if table is None else table
    recs = get_project_recorded_services(project.name, anchor_dir)
    statuses: list[dict[str, Any]] = []
    for svc in project.services:
        rec = recs.get(svc.name)
        if not isinstance(rec, dict) or not isinstance(rec.get("pid"), int):
            statuses.append(
                {
                    "name": svc.name,
                    "preferred_port": svc.port,
                    "port": svc.port,
                    "pid": None,
                    "state": "stopped",
                    "bumped": False,
                }
            )
            continue
        pid = rec["pid"]
        port = rec.get("port", svc.port)
        bumped = port != svc.port
        if pid in table:
            svc_state = "running" if port in ls else "starting"
        else:
            svc_state = "dead"
        statuses.append(
            {
                "name": svc.name,
                "preferred_port": svc.port,
                "port": port,
                "pid": pid,
                "state": svc_state,
                "bumped": bumped,
            }
        )
    return statuses


def is_project_running(
    project: ProjectConfig,
    anchor_dir: Path | None = None,
    *,
    table: dict[int, tuple[int, str]] | None = None,
) -> bool:
    table = proc_table() if table is None else table
    recs = get_project_recorded_services(project.name, anchor_dir)
    return any(
        isinstance(rec, dict) and isinstance(rec.get("pid"), int) and rec["pid"] in table
        for rec in recs.values()
    )


def stop_project(
    project: ProjectConfig,
    anchor_dir: Path | None = None,
    *,
    on_status: Callable[[str, str], None] | None = None,
) -> list[str]:
    """Stop ONLY PIDs recorded in state.json for this project using taskkill /PID <pid> /T /F."""
    recs = get_project_recorded_services(project.name, anchor_dir)
    table = proc_table()
    messages: list[str] = []
    for svc_name, rec in recs.items():
        if not isinstance(rec, dict):
            continue
        pid = rec.get("pid")
        port = rec.get("port")
        if not isinstance(pid, int):
            continue
        if pid in table:
            if on_status:
                on_status(f"Stopping {svc_name} (PID {pid})...", "info")
            kill_process_tree(pid)
            if isinstance(port, int):
                wait_port_released(port, timeout=4.0)
            msg = f"Stopped {svc_name} (PID {pid})."
        else:
            msg = f"{svc_name} (PID {pid}) was already stopped."
        messages.append(msg)

    clear_project_state(project.name, anchor_dir)
    summary = f"Stopped {project.name}" if messages else f"{project.name} was not running"
    set_last_action(project.name, "stop", summary, anchor_dir)
    return messages


def _wait_until_listening(
    pid: int,
    port: int,
    *,
    timeout_seconds: float = START_TIMEOUT_SECONDS,
    stop_event: threading.Event | None = None,
) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False, "cancelled"
        if port in listeners():
            return True, ""
        if pid not in proc_table():
            return False, "exited"
        if stop_event is not None:
            if stop_event.wait(0.5):
                return False, "cancelled"
        else:
            time.sleep(0.5)
    return False, "timeout"


def start_project(
    project: ProjectConfig,
    anchor_dir: Path | None = None,
    *,
    stop_event: threading.Event | None = None,
    on_status: Callable[[str, str], None] | None = None,
    timeout_seconds: float = START_TIMEOUT_SECONDS,
) -> dict[str, int]:
    """Start all services of `project` in saved registry order."""
    proj_root = Path(project.path)
    if not proj_root.is_dir():
        raise RegistryError(f"Project folder does not exist: '{project.path}'")

    # Only stops PIDs previously recorded in state.json for this project.
    stop_project(project, anchor_dir, on_status=on_status)

    ls = listeners()
    taken: set[int] = set()
    assigned_ports: dict[str, int] = {}

    for svc in project.services:
        if stop_event is not None and stop_event.is_set():
            stop_project(project, anchor_dir)
            raise InterruptedError("Start cancelled.")

        svc_cwd = (proj_root / svc.cwd).resolve()
        if not svc_cwd.is_dir():
            stop_project(project, anchor_dir)
            raise RegistryError(f"Service '{svc.name}' cwd does not exist: '{svc_cwd}'")

        final_port, bumped = pick_next_free_port(svc.port, taken, ls)
        if bumped and on_status:
            on_status(
                f"{svc.name}: preferred port {svc.port} is busy; using free port {final_port}.",
                "warning",
            )

        cmd = svc.command.replace("{port}", str(final_port))
        lpath = log_path(project.name, svc.name, anchor_dir)
        lpath.parent.mkdir(parents=True, exist_ok=True)
        if lpath.exists() and lpath.stat().st_size > MAX_LOG_BYTES:
            lpath.write_bytes(b"")

        env = {**os.environ, "PORT": str(final_port), "NO_COLOR": "1"}
        env.pop("FORCE_COLOR", None)

        if on_status:
            on_status(f"Starting {svc.name} on port {final_port}...", "info")

        with open(lpath, "ab") as log_file:
            banner = f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} start (port={final_port}): {cmd}\n"
            log_file.write(banner.encode("utf-8", errors="replace"))
            log_file.flush()
            proc = subprocess.Popen(
                ["cmd", "/c", cmd],
                cwd=str(svc_cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=NO_WINDOW | NEW_GROUP,
            )

        record_service_state(
            project.name,
            svc.name,
            pid=proc.pid,
            port=final_port,
            preferred_port=svc.port,
            anchor_dir=anchor_dir,
        )

        ok, reason = _wait_until_listening(
            proc.pid,
            final_port,
            timeout_seconds=timeout_seconds,
            stop_event=stop_event,
        )
        if not ok:
            stop_project(project, anchor_dir)
            if reason == "cancelled":
                raise InterruptedError("Start cancelled.")
            tail = "\n".join(read_log_tail(project.name, svc.name, anchor_dir, lines=12))
            detail = f"\nRecent log:\n{tail}" if tail else ""
            if reason == "exited":
                raise RuntimeError(
                    f"Service '{svc.name}' exited before listening on port {final_port}.{detail}"
                )
            raise RuntimeError(
                f"Service '{svc.name}' did not listen on port {final_port} within "
                f"{int(timeout_seconds)}s.{detail}"
            )

        assigned_ports[svc.name] = final_port
        ls[final_port] = proc.pid
        if on_status:
            on_status(f"{svc.name} is listening on :{final_port} (PID {proc.pid}).", "success")

    set_last_action(project.name, "start", f"Started {project.name}", anchor_dir)
    return assigned_ports


def read_log_tail(
    project_name: str,
    service_name: str,
    anchor_dir: Path | None = None,
    *,
    lines: int = 200,
) -> list[str]:
    path = log_path(project_name, service_name, anchor_dir)
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return content[-lines:]

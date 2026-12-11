"""Textual TUI for anchor: local Windows project, service, and port manager."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import Button, DataTable, Input, Label, ListItem, ListView, Static

import core


@dataclass(frozen=True)
class ThemePalette:
    name: str
    label: str
    background: str
    surface: str
    panel: str
    highlight_bg: str
    highlight_fg: str
    border_dim: str
    accent: str
    info: str
    success: str
    warning: str
    error: str
    foreground: str
    dim: str

    def to_textual_theme(self) -> Theme:
        return Theme(
            name=self.name,
            primary=self.accent,
            secondary=self.info,
            accent=self.accent,
            warning=self.warning,
            error=self.error,
            success=self.success,
            foreground=self.foreground,
            background=self.background,
            surface=self.surface,
            panel=self.panel,
            boost=self.highlight_bg,
            dark=True,
            variables={
                "block-cursor-background": self.highlight_bg,
                "block-cursor-foreground": self.highlight_fg,
                "block-cursor-blurred-background": self.panel,
                "block-cursor-blurred-foreground": self.foreground,
                "block-hover-background": self.panel,
                "border": self.border_dim,
                "border-blurred": self.border_dim,
                "scrollbar": self.border_dim,
                "scrollbar-hover": self.accent,
                "scrollbar-active": self.accent,
            },
        )


THEMES: tuple[ThemePalette, ...] = (
    ThemePalette(
        name="warm-mocha",
        label="Warm Mocha",
        background="#1e1a18",
        surface="#27221f",
        panel="#312924",
        highlight_bg="#4a372c",
        highlight_fg="#fff4eb",
        border_dim="#4a3f38",
        accent="#f6b079",
        info="#e9c496",
        success="#a6d189",
        warning="#ef9f76",
        error="#ea7676",
        foreground="#f2e5d7",
        dim="#a69588",
    ),
    ThemePalette(
        name="catppuccin-mocha",
        label="Catppuccin Mocha",
        background="#1e1e2e",
        surface="#242438",
        panel="#313244",
        highlight_bg="#45475a",
        highlight_fg="#cdd6f4",
        border_dim="#45475a",
        accent="#fab387",
        info="#89b4fa",
        success="#a6e3a1",
        warning="#f9e2af",
        error="#f38ba8",
        foreground="#cdd6f4",
        dim="#9399b2",
    ),
    ThemePalette(
        name="gruvbox-dark",
        label="Gruvbox Dark",
        background="#1d2021",
        surface="#282828",
        panel="#3c3836",
        highlight_bg="#504945",
        highlight_fg="#fbf1c7",
        border_dim="#504945",
        accent="#fe8019",
        info="#8ec07c",
        success="#b8bb26",
        warning="#fabd2f",
        error="#fb4934",
        foreground="#ebdbb2",
        dim="#a89984",
    ),
    ThemePalette(
        name="rose-pine",
        label="Rose Pine",
        background="#191724",
        surface="#1f1d2e",
        panel="#26233a",
        highlight_bg="#393552",
        highlight_fg="#e0def4",
        border_dim="#403d52",
        accent="#ebbcba",
        info="#9ccfd8",
        success="#9ccfd8",
        warning="#f6c177",
        error="#eb6f92",
        foreground="#e0def4",
        dim="#908caa",
    ),
    ThemePalette(
        name="nord",
        label="Nord",
        background="#2e3440",
        surface="#3b4252",
        panel="#434c5e",
        highlight_bg="#4c566a",
        highlight_fg="#eceff4",
        border_dim="#4c566a",
        accent="#88c0d0",
        info="#81a1c1",
        success="#a3be8c",
        warning="#ebcb8b",
        error="#bf616a",
        foreground="#eceff4",
        dim="#9aa7bd",
    ),
)

DEFAULT_PALETTE = THEMES[0]


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "..."


def _hints(palette: ThemePalette, pairs: list[tuple[str, str]]) -> Text:
    parts: list[tuple[str, str]] = []
    for idx, (key, label) in enumerate(pairs):
        parts.append((key, f"bold {palette.accent}"))
        suffix = f" {label}  " if idx + 1 < len(pairs) else f" {label}"
        parts.append((suffix, palette.dim))
    return Text.assemble(*parts)


def _apply_status(
    box: Vertical,
    label: Static,
    palette: ThemePalette,
    message: str,
    level: str = "info",
) -> None:
    for cls in ("status-info", "status-success", "status-warning", "status-error"):
        box.remove_class(cls)
    box.add_class(f"status-{level}")
    color = {
        "info": palette.info,
        "success": palette.success,
        "warning": palette.warning,
        "error": palette.error,
    }.get(level, palette.info)
    label.update(
        Text(
            message,
            style=f"bold {color}" if level in ("success", "warning", "error") else palette.foreground,
        )
    )


class LogsScreen(Screen[None]):
    """Tail of the selected service log, refreshable with r."""

    BINDINGS = [
        Binding("r", "refresh_logs", "Refresh"),
        Binding("up", "scroll_up", "Up"),
        Binding("down", "scroll_down", "Down"),
        Binding("escape", "go_back", "Back"),
    ]

    def __init__(
        self,
        project_name: str,
        service_name: str,
        palette: ThemePalette = DEFAULT_PALETTE,
        anchor_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._project_name = project_name
        self._service_name = service_name
        self._palette = palette
        self._anchor_dir = anchor_dir

    def compose(self) -> ComposeResult:
        lpath = core.log_path(self._project_name, self._service_name, self._anchor_dir)
        with Vertical(id="title-box", classes="box"):
            with Horizontal(id="title-row"):
                yield Static(f"Logs: {self._project_name} / {self._service_name}", id="title-text")
                yield Static("", id="progress-label")
            yield Static(str(lpath), id="subtitle-text")

        with Vertical(id="table-box", classes="box") as log_box:
            log_box.border_title = "Log Tail (last 200 lines)"
            with VerticalScroll(id="logs-scroll"):
                yield Static("", id="logs-text")

        with Vertical(id="status-box", classes="box status-info") as status_box:
            status_box.border_title = "Status"
            with VerticalScroll(id="status-scroll"):
                yield Static("", id="status-text")

        yield Static(
            _hints(self._palette, [("r", "Refresh"), ("Up/Down", "Scroll"), ("Esc", "Back")]),
            id="key-hints",
        )

    def on_mount(self) -> None:
        self.query_one("#logs-scroll", VerticalScroll).can_focus = False
        self.query_one("#status-scroll", VerticalScroll).can_focus = False
        self.action_refresh_logs()

    def action_refresh_logs(self) -> None:
        lines = core.read_log_tail(
            self._project_name,
            self._service_name,
            self._anchor_dir,
            lines=200,
        )
        p = self._palette
        if not lines:
            self.query_one("#logs-text", Static).update(
                Text("(No log output yet.)", style=p.dim)
            )
            self.query_one("#progress-label", Static).update(Text("0 lines", style=p.dim))
            self._set_status("No log file or output found yet. Press r to refresh.", "info")
            return

        styled = Text()
        for idx, line in enumerate(lines):
            lower = line.lower()
            if any(tok in lower for tok in ("error", "traceback", "exception", "fatal", "failed")):
                style = p.error
            elif line.startswith("--- "):
                style = f"bold {p.accent}"
            else:
                style = p.foreground
            styled.append(line + ("\n" if idx + 1 < len(lines) else ""), style=style)

        self.query_one("#logs-text", Static).update(styled)
        self.query_one("#progress-label", Static).update(
            Text(f"{len(lines)} lines", style=f"bold {p.info}")
        )
        self.query_one("#logs-scroll", VerticalScroll).scroll_end(animate=False)
        self._set_status("Log refreshed. Press r to refresh again.", "success")

    def _set_status(self, msg: str, level: str = "info") -> None:
        _apply_status(
            self.query_one("#status-box", Vertical),
            self.query_one("#status-text", Static),
            self._palette,
            msg,
            level,
        )

    def action_scroll_up(self) -> None:
        self.query_one("#logs-scroll", VerticalScroll).scroll_up(animate=False)

    def action_scroll_down(self) -> None:
        self.query_one("#logs-scroll", VerticalScroll).scroll_down(animate=False)

    def action_go_back(self) -> None:
        self.dismiss(None)


class PortsScreen(Screen[None]):
    """Shows all configured and active ports across projects, with explicit Clear Port."""

    BINDINGS = [
        Binding("up", "prev_row", "Prev row"),
        Binding("down", "next_row", "Next row"),
        Binding("c", "request_clear", "Clear Port"),
        Binding("y", "confirm_clear", "Yes"),
        Binding("n", "cancel_clear", "No"),
        Binding("r", "refresh_ports", "Refresh"),
        Binding("escape", "go_back", "Back"),
    ]

    def __init__(
        self,
        palette: ThemePalette = DEFAULT_PALETTE,
        anchor_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._palette = palette
        self._anchor_dir = anchor_dir
        self._rows: list[core.PortRow] = []
        self._armed_port: int | None = None
        self._armed_pid: int | None = None
        self._dup_warning: str = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="title-box", classes="box"):
            with Horizontal(id="title-row"):
                yield Static("Ports", id="title-text")
                yield Static("", id="progress-label")
            yield Static(
                "All project ports across anchor. Use c to clear a foreign port.",
                id="subtitle-text",
            )

        with Vertical(id="table-box", classes="box") as table_box:
            table_box.border_title = "Port Table"
            yield DataTable(id="ports-table", zebra_stripes=True)

        with Vertical(id="status-box", classes="box status-info") as status_box:
            status_box.border_title = "Status"
            with VerticalScroll(id="status-scroll"):
                yield Static("", id="status-text")

        yield Static(
            _hints(
                self._palette,
                [("Up/Down", "Row"), ("c", "Clear Port"), ("r", "Refresh"), ("Esc", "Back")],
            ),
            id="key-hints",
        )

    def on_mount(self) -> None:
        table = self.query_one("#ports-table", DataTable)
        table.cursor_type = "row"
        table.can_focus = False
        self.query_one("#status-scroll", VerticalScroll).can_focus = False
        table.add_columns("Port", "Project", "Service", "PID", "Process", "Status", "Kind")
        self.action_refresh_ports()

    def _set_status(self, msg: str, level: str = "info") -> None:
        _apply_status(
            self.query_one("#status-box", Vertical),
            self.query_one("#status-text", Static),
            self._palette,
            msg,
            level,
        )

    def action_refresh_ports(self, *, keep_status: bool = False) -> None:
        self._armed_port = None
        self._armed_pid = None
        p = self._palette
        table = self.query_one("#ports-table", DataTable)
        table.clear()

        try:
            projects = core.load_registry(self._anchor_dir)
        except core.RegistryError as exc:
            self._rows = []
            self._set_status(f"Registry error: {exc}", "error")
            return

        dups = core.find_duplicate_preferred_ports(projects)
        self._rows = core.inspect_all_ports(projects, self._anchor_dir)

        for row in self._rows:
            if row.status == "free":
                status_text = Text("free", style=f"bold {p.success}")
                pid_text = Text("-", style=p.dim)
            elif row.status == "held by anchor":
                status_text = Text("held by anchor", style=f"bold {p.info}")
                pid_text = Text(str(row.pid or "-"), style=p.info)
            else:
                status_text = Text("held by other", style=f"bold {p.warning}")
                pid_text = Text(str(row.pid or "-"), style=p.warning)

            table.add_row(
                Text(str(row.port), style=f"bold {p.foreground}"),
                Text(row.project, style=p.foreground),
                Text(row.service, style=p.foreground),
                pid_text,
                Text(_truncate(row.exe, 20), style=p.dim),
                status_text,
                Text(row.note, style=p.dim),
            )

        if self._rows:
            table.move_cursor(row=0)

        self.query_one("#progress-label", Static).update(
            Text(f"{len(self._rows)} port(s)", style=f"bold {p.info}")
        )

        dup_lines = [
            f"Port {port} is preferred by multiple services: "
            + ", ".join(f"{proj}/{svc}" for proj, svc in owners)
            for port, owners in sorted(dups.items())
        ]
        self._dup_warning = "\n".join(dup_lines)

        if not keep_status:
            if self._dup_warning:
                self._set_status(f"WARNING:\n{self._dup_warning}", "warning")
            elif not self._rows:
                self._set_status("No ports registered yet.", "info")
            else:
                self._set_status("No duplicate preferred ports detected.", "success")

    def _selected_row(self) -> core.PortRow | None:
        if not self._rows:
            return None
        table = self.query_one("#ports-table", DataTable)
        idx = max(0, min(len(self._rows) - 1, table.cursor_row))
        return self._rows[idx]

    def action_prev_row(self) -> None:
        table = self.query_one("#ports-table", DataTable)
        if table.row_count > 0:
            self._armed_port = None
            self._armed_pid = None
            table.move_cursor(row=max(0, table.cursor_row - 1))

    def action_next_row(self) -> None:
        table = self.query_one("#ports-table", DataTable)
        if table.row_count > 0:
            self._armed_port = None
            self._armed_pid = None
            table.move_cursor(row=min(table.row_count - 1, table.cursor_row + 1))

    def action_request_clear(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        if row.status == "free":
            self._set_status(f"Port {row.port} is already free.", "info")
            return
        if row.status == "held by anchor":
            self._set_status(
                f"Port {row.port} is held by anchor ({row.project}/{row.service}). "
                "Stop that project from its Project screen instead.",
                "warning",
            )
            return
        self._armed_port = row.port
        self._armed_pid = row.pid
        self._set_status(
            f"Clear foreign port {row.port} held by {row.exe} (PID {row.pid})?\n"
            "Press y to kill this process tree, or n / Esc to cancel.",
            "error",
        )

    def action_confirm_clear(self) -> None:
        if self._armed_port is None:
            return
        port = self._armed_port
        self._armed_port = None
        self._armed_pid = None
        _, msg = core.clear_foreign_port(port, anchor_dir=self._anchor_dir)
        self.action_refresh_ports(keep_status=True)
        extra = f"\nWARNING:\n{self._dup_warning}" if self._dup_warning else ""
        self._set_status(f"{msg}{extra}", "success" if not self._dup_warning else "warning")

    def action_cancel_clear(self) -> None:
        if self._armed_port is None:
            return
        self._armed_port = None
        self._armed_pid = None
        self._set_status("Clear Port cancelled.", "info")

    def action_go_back(self) -> None:
        if self._armed_port is not None:
            self.action_cancel_clear()
            return
        self.dismiss(None)


class AddProjectScreen(Screen[core.ProjectConfig | None]):
    """Add a project: folder path, default name, and one or more services."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(
        self,
        existing_names: set[str],
        palette: ThemePalette = DEFAULT_PALETTE,
    ) -> None:
        super().__init__()
        self._existing_names = {n.lower() for n in existing_names}
        self._palette = palette
        self._services: list[core.ServiceConfig] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="title-box", classes="box"):
            yield Static("Add Project", id="title-text")
            yield Static(
                "Enter folder path (name defaults to folder name), then add one or more services.",
                id="subtitle-text",
            )

        with VerticalScroll(id="form-box", classes="box"):
            yield Label("Project Folder Path:", classes="form-label")
            yield Input(id="add-path", placeholder=r"C:\code\my-app")
            yield Label("Project Name (optional, defaults to folder name):", classes="form-label")
            yield Input(id="add-name", placeholder="Defaults to folder name")

            with Horizontal(id="svc-row-top"):
                with Vertical(classes="form-col"):
                    yield Label("Service Name:", classes="form-label")
                    yield Input(id="svc-name", placeholder="app")
                with Vertical(classes="form-col"):
                    yield Label("Working Dir (relative):", classes="form-label")
                    yield Input(value=".", id="svc-cwd", placeholder=".")
                with Vertical(classes="form-col-port"):
                    yield Label("Preferred Port:", classes="form-label")
                    yield Input(id="svc-port", placeholder="3000")

            yield Label("Command (use {port} or read PORT env):", classes="form-label")
            yield Input(id="svc-cmd", placeholder="npm run dev -- --port {port}")

        with Vertical(id="staged-box", classes="box") as staged_box:
            staged_box.border_title = "Services to Save"
            yield DataTable(id="staged-table", zebra_stripes=True)

        with Horizontal(id="controls-bar", classes="box"):
            yield Button("Add Service", id="add-svc-btn")
            yield Button("Save Project", id="save-proj-btn")
            yield Button("Cancel (Esc)", id="cancel-proj-btn")

        with Vertical(id="status-box", classes="box status-info") as status_box:
            status_box.border_title = "Status"
            with VerticalScroll(id="status-scroll"):
                yield Static(
                    "Fill folder path, command, and port, then Save Project (or Add Service for more).",
                    id="status-text",
                )

        yield Static(
            _hints(self._palette, [("Tab", "Next Field"), ("Enter", "Activate Button"), ("Esc", "Cancel")]),
            id="key-hints",
        )

    def on_mount(self) -> None:
        table = self.query_one("#staged-table", DataTable)
        table.cursor_type = "none"
        table.can_focus = False
        self.query_one("#status-scroll", VerticalScroll).can_focus = False
        table.add_columns("#", "Service", "Cwd", "Port", "Command")
        self.query_one("#add-path", Input).focus()

    def _set_status(self, msg: str, level: str = "info") -> None:
        _apply_status(
            self.query_one("#status-box", Vertical),
            self.query_one("#status-text", Static),
            self._palette,
            msg,
            level,
        )

    def _render_staged(self) -> None:
        p = self._palette
        table = self.query_one("#staged-table", DataTable)
        table.clear()
        for idx, svc in enumerate(self._services, start=1):
            table.add_row(
                Text(str(idx), style=p.dim),
                Text(svc.name, style=p.foreground),
                Text(svc.cwd, style=p.dim),
                Text(str(svc.port), style=p.info),
                Text(_truncate(svc.command, 45), style=p.foreground),
            )

    def _parse_service_inputs(self) -> core.ServiceConfig | None:
        raw_name = self.query_one("#svc-name", Input).value.strip()
        raw_cwd = self.query_one("#svc-cwd", Input).value.strip() or "."
        raw_cmd = self.query_one("#svc-cmd", Input).value.strip()
        raw_port = self.query_one("#svc-port", Input).value.strip()

        if not raw_name:
            raw_name = "app" if not self._services else f"service-{len(self._services) + 1}"

        try:
            port = int(raw_port)
        except ValueError:
            self._set_status("Preferred port must be an integer between 1 and 65535.", "error")
            return None

        try:
            svc = core.validate_service_dict(
                {"name": raw_name, "cwd": raw_cwd, "command": raw_cmd, "port": port},
                len(self._services),
                "new-project",
            )
        except core.RegistryError as exc:
            self._set_status(str(exc), "error")
            return None

        if any(s.name.lower() == svc.name.lower() for s in self._services):
            self._set_status(f"Duplicate service name '{svc.name}'.", "error")
            return None

        return svc

    def _add_service(self) -> None:
        svc = self._parse_service_inputs()
        if svc is None:
            return
        self._services.append(svc)
        self._render_staged()
        self.query_one("#svc-name", Input).value = ""
        self.query_one("#svc-cwd", Input).value = "."
        self.query_one("#svc-cmd", Input).value = ""
        self.query_one("#svc-port", Input).value = ""
        self._set_status(
            f"Added service '{svc.name}' (port {svc.port}). Add another or press Save Project.",
            "success",
        )
        self.query_one("#svc-name", Input).focus()

    def _save_project(self) -> None:
        raw_path = self.query_one("#add-path", Input).value.strip()
        if not raw_path:
            self._set_status("Project folder path is required.", "error")
            return
        proj_path = Path(raw_path).expanduser()
        if not proj_path.is_dir():
            self._set_status(f"Project folder does not exist: '{proj_path}'", "error")
            return

        proj_name = self.query_one("#add-name", Input).value.strip() or proj_path.name
        if proj_name.lower() in self._existing_names:
            self._set_status(f"Project '{proj_name}' already exists.", "error")
            return

        services = list(self._services)
        has_pending_svc = any(
            self.query_one(sel, Input).value.strip()
            for sel in ("#svc-name", "#svc-cmd", "#svc-port")
        )
        if has_pending_svc or not services:
            svc = self._parse_service_inputs()
            if svc is None:
                return
            services.append(svc)

        try:
            proj = core.validate_project_dict(
                {
                    "name": proj_name,
                    "path": str(proj_path),
                    "services": [
                        {"name": s.name, "cwd": s.cwd, "command": s.command, "port": s.port}
                        for s in services
                    ],
                },
                0,
            )
        except core.RegistryError as exc:
            self._set_status(str(exc), "error")
            return

        self.dismiss(proj)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "add-svc-btn":
            self._add_service()
        elif event.button.id == "save-proj-btn":
            self._save_project()
        elif event.button.id == "cancel-proj-btn":
            self.action_cancel()


class ProjectScreen(Screen[None]):
    """Services view for one project: start, stop, restart, logs."""

    BINDINGS = [
        Binding("up", "prev_row", "Prev service"),
        Binding("down", "next_row", "Next service"),
        Binding("s", "start_project", "Start"),
        Binding("x", "stop_project", "Stop"),
        Binding("r", "restart_project", "Restart"),
        Binding("l", "open_logs", "Logs"),
        Binding("escape", "go_back", "Back"),
    ]

    def __init__(
        self,
        project: core.ProjectConfig,
        palette: ThemePalette = DEFAULT_PALETTE,
        anchor_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._project = project
        self._palette = palette
        self._anchor_dir = anchor_dir
        self._worker_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._op_active = False

    def compose(self) -> ComposeResult:
        with Vertical(id="title-box", classes="box"):
            with Horizontal(id="title-row"):
                yield Static(self._project.name, id="title-text")
                yield Static("Idle", id="progress-label")
            yield Static(self._project.path, id="subtitle-text")

        with Vertical(id="table-box", classes="box") as table_box:
            table_box.border_title = "Services"
            yield DataTable(id="services-table", zebra_stripes=True)

        with Vertical(id="status-box", classes="box status-info") as status_box:
            status_box.border_title = "Status"
            with VerticalScroll(id="status-scroll"):
                yield Static("Press s to start, x to stop, r to restart, l for logs.", id="status-text")

        yield Static(
            _hints(
                self._palette,
                [
                    ("Up/Down", "Service"),
                    ("s", "Start"),
                    ("x", "Stop"),
                    ("r", "Restart"),
                    ("l", "Logs"),
                    ("Esc", "Back"),
                ],
            ),
            id="key-hints",
        )

    def on_mount(self) -> None:
        table = self.query_one("#services-table", DataTable)
        table.cursor_type = "row"
        table.can_focus = False
        self.query_one("#status-scroll", VerticalScroll).can_focus = False
        table.add_columns("Service", "Port", "PID", "State", "Command")
        self._refresh_table()

    def _set_progress(self, text: str, level: str = "info") -> None:
        p = self._palette
        color = {
            "info": p.info,
            "success": p.success,
            "warning": p.warning,
            "error": p.error,
        }.get(level, p.info)
        self.query_one("#progress-label", Static).update(Text(text, style=f"bold {color}"))

    def _set_status(self, msg: str, level: str = "info") -> None:
        _apply_status(
            self.query_one("#status-box", Vertical),
            self.query_one("#status-text", Static),
            self._palette,
            msg,
            level,
        )

    def _refresh_table(self) -> None:
        p = self._palette
        table = self.query_one("#services-table", DataTable)
        prev_row = table.cursor_row if table.row_count > 0 else 0
        table.clear()

        statuses = core.get_project_runtime_status(self._project, self._anchor_dir)
        any_running = False
        for svc, st in zip(self._project.services, statuses):
            port_str = (
                f"{st['port']} (pref {st['preferred_port']})"
                if st["bumped"]
                else str(st["port"])
            )
            pid_str = str(st["pid"]) if st["pid"] is not None else "-"
            state = st["state"]
            if state == "running":
                any_running = True
                state_text = Text("RUNNING", style=f"bold {p.success}")
            elif state == "starting":
                any_running = True
                state_text = Text("STARTING", style=f"bold {p.warning}")
            elif state == "dead":
                state_text = Text("DEAD", style=f"bold {p.error}")
            else:
                state_text = Text("STOPPED", style=p.dim)

            table.add_row(
                Text(svc.name, style=p.foreground),
                Text(port_str, style=p.warning if st["bumped"] else p.info),
                Text(pid_str, style=p.dim),
                state_text,
                Text(_truncate(svc.command, 42), style=p.dim),
            )

        if self._project.services:
            table.move_cursor(row=max(0, min(len(self._project.services) - 1, prev_row)))
        if not self._op_active:
            self._set_progress("Running" if any_running else "Stopped", "success" if any_running else "info")

    def action_prev_row(self) -> None:
        table = self.query_one("#services-table", DataTable)
        if table.row_count > 0:
            table.move_cursor(row=max(0, table.cursor_row - 1))

    def action_next_row(self) -> None:
        table = self.query_one("#services-table", DataTable)
        if table.row_count > 0:
            table.move_cursor(row=min(table.row_count - 1, table.cursor_row + 1))

    def _launch_op(self, op: str) -> None:
        if self._op_active:
            self._set_status("An operation is already running. Please wait.", "warning")
            return
        self._stop_event.clear()
        self._op_active = True
        label = {"start": "Starting...", "stop": "Stopping...", "restart": "Restarting..."}[op]
        self._set_progress(label, "warning")
        self._set_status(f"{label}", "info")
        worker = threading.Thread(target=self._run_worker, args=(op,), daemon=True)
        self._worker_thread = worker
        worker.start()

    def _run_worker(self, op: str) -> None:
        def post_status(msg: str, level: str = "info") -> None:
            if not self.is_mounted:
                return
            try:
                self.app.call_from_thread(self._set_status, msg, level)
                self.app.call_from_thread(self._refresh_table)
            except RuntimeError:
                pass

        try:
            if op == "stop":
                msgs = core.stop_project(
                    self._project,
                    self._anchor_dir,
                    on_status=post_status,
                )
                summary = "\n".join(msgs) if msgs else f"{self._project.name} was not running."
                post_status(summary, "info")
                self.app.call_from_thread(self._set_progress, "Stopped", "info")
            else:
                if op == "restart":
                    core.stop_project(self._project, self._anchor_dir, on_status=post_status)
                ports = core.start_project(
                    self._project,
                    self._anchor_dir,
                    stop_event=self._stop_event,
                    on_status=post_status,
                )
                core.set_last_action(
                    self._project.name,
                    op,
                    f"{op.capitalize()}ed {self._project.name}",
                    self._anchor_dir,
                )
                summary = ", ".join(f"{name}:{port}" for name, port in ports.items())
                post_status(f"{self._project.name} running ({summary}).", "success")
                self.app.call_from_thread(self._set_progress, "Running", "success")
        except InterruptedError:
            post_status("Operation cancelled.", "warning")
            self.app.call_from_thread(self._set_progress, "Cancelled", "warning")
        except (core.RegistryError, RuntimeError, OSError) as exc:
            post_status(str(exc), "error")
            self.app.call_from_thread(self._set_progress, "Error", "error")
        finally:
            try:
                self.app.call_from_thread(self._finish_worker)
            except RuntimeError:
                self._op_active = False

    def _finish_worker(self) -> None:
        self._op_active = False
        self._refresh_table()

    def action_start_project(self) -> None:
        self._launch_op("start")

    def action_stop_project(self) -> None:
        self._launch_op("stop")

    def action_restart_project(self) -> None:
        self._launch_op("restart")

    def action_open_logs(self) -> None:
        if not self._project.services:
            return
        table = self.query_one("#services-table", DataTable)
        idx = max(0, min(len(self._project.services) - 1, table.cursor_row))
        svc = self._project.services[idx]
        self.app.push_screen(
            LogsScreen(
                self._project.name,
                svc.name,
                palette=self._palette,
                anchor_dir=self._anchor_dir,
            )
        )

    def action_go_back(self) -> None:
        if self._op_active:
            self._stop_event.set()
            self._set_status("Cancelling active operation... wait a moment then press Esc.", "warning")
            return
        self.dismiss(None)


class AnchorApp(App[None]):
    """Multi-theme Textual TUI for managing local Windows projects and ports."""

    CSS = """
    Screen {
        background: $background;
        color: $foreground;
        layout: vertical;
        padding: 0 1;
    }

    .box {
        border: round $border;
        background: $surface;
        padding: 0 1;
        margin-bottom: 0;
    }

    #title-box {
        border: round $accent;
        height: auto;
        padding: 0 1;
    }

    #title-row {
        height: auto;
        width: 1fr;
    }

    #title-text {
        color: $accent;
        text-style: bold;
        width: 1fr;
    }

    #progress-label {
        color: $secondary;
        text-style: bold;
        width: auto;
    }

    #subtitle-text {
        color: $text-muted;
    }

    #menu-box {
        height: auto;
        min-height: 6;
        max-height: 16;
        padding: 0 1;
    }

    #menu-box:focus-within {
        border: round $accent;
    }

    #project-list {
        background: $surface;
        height: auto;
        max-height: 14;
        border: none;
    }

    #project-list > ListItem {
        padding: 0 2;
        color: $foreground;
        background: $surface;
    }

    #project-list > ListItem > Label {
        width: 1fr;
        background: transparent;
    }

    #project-list > ListItem:hover,
    #project-list > ListItem.-hovered,
    #project-list > ListItem.-highlight,
    #project-list:focus > ListItem.-highlight {
        background: $block-cursor-background;
        color: $accent;
        text-style: bold;
    }

    #table-box {
        height: auto;
        min-height: 6;
        max-height: 16;
        border: round $border;
    }

    #staged-box {
        height: auto;
        min-height: 5;
        max-height: 9;
        border: round $border;
    }

    DataTable {
        background: $surface;
        color: $foreground;
        height: auto;
        max-height: 14;
    }

    DataTable > .datatable--cursor {
        background: $block-cursor-background;
        color: $block-cursor-foreground;
        text-style: bold;
    }

    DataTable > .datatable--header {
        background: $panel;
        color: $accent;
        text-style: bold;
    }

    DataTable > .datatable--even-row {
        background: $surface;
    }

    DataTable > .datatable--odd-row {
        background: $background;
    }

    #status-box {
        height: 1fr;
        min-height: 5;
        border: round $secondary;
    }

    #status-box.status-info {
        border: round $secondary;
    }

    #status-box.status-success {
        border: round $success;
    }

    #status-box.status-warning {
        border: round $warning;
    }

    #status-box.status-error {
        border: round $error;
    }

    #status-scroll, #logs-scroll {
        height: 1fr;
    }

    #form-box {
        height: auto;
        max-height: 16;
        padding: 0 1;
    }

    .form-label {
        color: $secondary;
        text-style: bold;
    }

    #form-box Input {
        background: $background;
        color: $foreground;
        border: tall $border;
        margin-bottom: 0;
    }

    #form-box Input:focus {
        border: tall $accent;
    }

    #svc-row-top {
        height: auto;
    }

    .form-col {
        width: 1fr;
        height: auto;
        margin-right: 1;
    }

    .form-col-port {
        width: 18;
        height: auto;
    }

    #controls-bar {
        height: auto;
        padding: 0 1;
        align: left middle;
    }

    #controls-bar Button {
        height: 3;
        min-width: 10;
        margin-right: 1;
        padding: 0 2;
        background: $panel;
        color: $foreground;
        border: round $border;
    }

    #controls-bar Button:hover,
    #controls-bar Button:focus {
        background: $block-cursor-background;
        color: $accent;
        text-style: bold;
        border: round $accent;
    }

    #controls-bar #save-proj-btn {
        background: $success;
        color: $background;
        text-style: bold;
        border: round $success;
    }

    #controls-bar #save-proj-btn:hover,
    #controls-bar #save-proj-btn:focus {
        background: $accent;
        color: $background;
        border: round $accent;
    }

    #key-hints {
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("a", "add_project", "Add"),
        Binding("d", "request_delete", "Delete"),
        Binding("y", "confirm_delete", "Confirm Delete"),
        Binding("n", "cancel_delete", "Cancel Delete"),
        Binding("escape", "cancel_delete", "Cancel"),
        Binding("p", "open_ports", "Ports"),
        Binding("t", "cycle_theme", "Theme"),
        Binding("q", "quit_app", "Quit"),
    ]

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        anchor_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self._config_path = config_path or core.DEFAULT_CONFIG_PATH
        self._anchor_dir = anchor_dir
        self._projects: list[core.ProjectConfig] = []
        self._theme_index = 0
        self._startup_errors: list[str] = []
        self._confirm_delete_name: str | None = None

        for palette in THEMES:
            self.register_theme(palette.to_textual_theme())

        try:
            cfg = core.load_config(self._config_path)
            names = [t.name for t in THEMES]
            if cfg.ui.theme in names:
                self._theme_index = names.index(cfg.ui.theme)
        except core.ConfigError as exc:
            self._startup_errors.append(str(exc))

        self.theme = self.active_palette.name

    @property
    def active_palette(self) -> ThemePalette:
        return THEMES[self._theme_index]

    def compose(self) -> ComposeResult:
        with Vertical(id="title-box", classes="box"):
            with Horizontal(id="title-row"):
                yield Static("anchor", id="title-text")
                yield Static(f"Theme: {self.active_palette.label}", id="progress-label")
            yield Static(
                f"Registry & state: {core.get_anchor_dir(self._anchor_dir)}",
                id="subtitle-text",
            )

        with Vertical(id="menu-box", classes="box") as menu_box:
            menu_box.border_title = "Projects"
            yield ListView(id="project-list")

        with Vertical(id="status-box", classes="box status-info") as status_box:
            status_box.border_title = "Status"
            with VerticalScroll(id="status-scroll"):
                yield Static("", id="status-text")

        yield Static(self._main_hints(), id="key-hints")

    def _main_hints(self) -> Text:
        return _hints(
            self.active_palette,
            [
                ("Enter", "Open"),
                ("a", "Add"),
                ("d", "Delete"),
                ("p", "Ports"),
                ("t", "Theme"),
                ("q", "Quit"),
            ],
        )

    def _set_status(self, msg: str, level: str = "info") -> None:
        _apply_status(
            self.query_one("#status-box", Vertical),
            self.query_one("#status-text", Static),
            self.active_palette,
            msg,
            level,
        )

    def on_mount(self) -> None:
        self.query_one("#status-scroll", VerticalScroll).can_focus = False
        self._reload_projects(keep_status=bool(self._startup_errors))
        if self._startup_errors:
            self._set_status("\n".join(self._startup_errors), "error")
        self.query_one("#project-list", ListView).focus()

    def _reload_projects(self, *, keep_status: bool = False) -> None:
        self._confirm_delete_name = None
        lv = self.query_one("#project-list", ListView)
        prev_idx = lv.index or 0
        lv.clear()

        try:
            self._projects = core.load_registry(self._anchor_dir)
        except core.RegistryError as exc:
            self._projects = []
            self._set_status(f"Registry error: {exc}", "error")
            return

        table = core.proc_table()
        p = self.active_palette
        for proj in self._projects:
            running = core.is_project_running(proj, self._anchor_dir, table=table)
            marker = "[RUNNING]" if running else "[STOPPED]"
            marker_style = f"bold {p.success}" if running else p.dim
            line = Text.assemble(
                (f"{marker} ", marker_style),
                (proj.name, f"bold {p.foreground}"),
                (f"  ({len(proj.services)} svc)  ", p.info),
                (_truncate(proj.path, 48), p.dim),
            )
            lv.append(ListItem(Label(line)))

        if self._projects:
            lv.index = max(0, min(len(self._projects) - 1, prev_idx))
            if not keep_status:
                dups = core.find_duplicate_preferred_ports(self._projects)
                if dups:
                    ports_str = ", ".join(str(port) for port in sorted(dups))
                    self._set_status(
                        f"Duplicate preferred ports: {ports_str}. Press p to inspect Ports.",
                        "warning",
                    )
                else:
                    self._set_status(
                        f"{len(self._projects)} project(s) loaded. Press Enter to open.",
                        "info",
                    )
        elif not keep_status:
            self._set_status("No projects registered yet. Press a to add a project.", "info")

    def _selected_project(self) -> core.ProjectConfig | None:
        lv = self.query_one("#project-list", ListView)
        if not self._projects or lv.index is None:
            return None
        if 0 <= lv.index < len(self._projects):
            return self._projects[lv.index]
        return None

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if event.list_view.id == "project-list" and self._confirm_delete_name is not None:
            self._confirm_delete_name = None
            self._set_status("Delete cancelled.", "info")

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        # React strictly to Enter/click selection, never highlight changes.
        if event.list_view.id != "project-list":
            return
        proj = self._selected_project()
        if proj is None:
            return
        self._confirm_delete_name = None
        self.push_screen(
            ProjectScreen(proj, palette=self.active_palette, anchor_dir=self._anchor_dir),
            callback=lambda _res: self._on_child_closed(),
        )

    def _on_child_closed(self) -> None:
        self._reload_projects()
        self.query_one("#project-list", ListView).focus()

    def action_add_project(self) -> None:
        self._confirm_delete_name = None
        existing = {p.name for p in self._projects}
        self.push_screen(
            AddProjectScreen(existing, palette=self.active_palette),
            callback=self._on_project_added,
        )

    def _on_project_added(self, proj: core.ProjectConfig | None) -> None:
        if proj is None:
            self.query_one("#project-list", ListView).focus()
            return
        try:
            core.add_project(proj, self._anchor_dir)
            self._reload_projects(keep_status=True)
            self._set_status(f"Added project '{proj.name}'.", "success")
        except core.RegistryError as exc:
            self._set_status(str(exc), "error")
        self.query_one("#project-list", ListView).focus()

    def action_request_delete(self) -> None:
        proj = self._selected_project()
        if proj is None:
            return
        if core.is_project_running(proj, self._anchor_dir):
            self._set_status(
                f"'{proj.name}' has running services. Open it and press x to stop first.",
                "warning",
            )
            return
        self._confirm_delete_name = proj.name
        self._set_status(
            f"Delete project '{proj.name}' from registry? Press y to confirm, n / Esc to cancel.",
            "error",
        )

    def action_confirm_delete(self) -> None:
        if self._confirm_delete_name is None:
            return
        name = self._confirm_delete_name
        self._confirm_delete_name = None
        try:
            core.delete_project(name, self._anchor_dir)
            self._reload_projects(keep_status=True)
            self._set_status(f"Deleted project '{name}' from registry.", "success")
        except core.RegistryError as exc:
            self._set_status(str(exc), "error")

    def action_cancel_delete(self) -> None:
        if self._confirm_delete_name is None:
            return
        self._confirm_delete_name = None
        self._set_status("Delete cancelled.", "info")

    def action_open_ports(self) -> None:
        self._confirm_delete_name = None
        self.push_screen(
            PortsScreen(palette=self.active_palette, anchor_dir=self._anchor_dir),
            callback=lambda _res: self._on_child_closed(),
        )

    def action_cycle_theme(self) -> None:
        self._theme_index = (self._theme_index + 1) % len(THEMES)
        palette = self.active_palette
        self.theme = palette.name
        self.query_one("#progress-label", Static).update(
            Text(f"Theme: {palette.label}", style=f"bold {palette.info}")
        )
        self.query_one("#key-hints", Static).update(self._main_hints())
        self._reload_projects(keep_status=True)
        note = ""
        try:
            core.save_theme(palette.name, config_path=self._config_path)
            note = " (saved to config.toml)"
        except (OSError, core.ConfigError):
            pass
        self._set_status(f"Theme switched to {palette.label}{note}.", "info")

    def action_quit_app(self) -> None:
        self.exit()


if __name__ == "__main__":
    core.ensure_windows()
    AnchorApp().run()

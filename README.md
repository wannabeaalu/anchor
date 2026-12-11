# anchor

Windows-only Python 3.11 Textual TUI for keeping a registry of local projects, starting and stopping their services cleanly, and inspecting port ownership.

## Setup & Launch

```cmd
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
anchor.bat
```

Or run directly with the venv interpreter:

```cmd
.venv\Scripts\python.exe tui.py
```

Run tests (uses Python stdlib `unittest` only):

```cmd
python -m unittest test_core.py
```

## Screens & Keys

- **Projects (Main)**: `Enter` open project, `a` add project, `d` delete (confirm with `y`), `p` open Ports screen, `t` switch theme (saved to `config.toml`), `q` quit.
- **Add Project**: Enter folder path (must exist), optional project name (defaults to folder name), and one or more services (`name`, relative `cwd`, `command`, preferred `port`).
- **Project**: `Up/Down` select service, `s` start all services in saved order, `x` stop anchor-managed processes, `r` restart, `l` view service log tail, `Esc` back.
- **Ports**: Lists preferred ports (plus any active bumped ports) across all projects (`free`, `held by anchor`, `held by other`), warns on duplicate preferred ports, `c` clear foreign port (confirm with `y`), `r` refresh, `Esc` back.
- **Logs**: Tail of the last 200 lines of the selected service log, `r` refresh, `Up/Down` scroll, `Esc` back.

## Data Locations

All runtime data is stored globally under `%USERPROFILE%\.anchor\` (never inside project folders):

- `%USERPROFILE%\.anchor\registry.json`: Registered projects (`name`, `path`, `services[]` with `name`, `cwd`, `command`, `port`).
- `%USERPROFILE%\.anchor\state.json`: Running PIDs and assigned ports per project/service, plus `last_action`.
- `%USERPROFILE%\.anchor\logs\<project>\<service>.log`: Combined stdout/stderr output for each service.

## Assumptions

- **Windows only**: Uses `cmd /c`, `CREATE_NO_WINDOW`, `netstat -ano`, `taskkill /PID <pid> /T /F`, and Win32 `CreateToolhelp32Snapshot` via `ctypes`.
- **Port configuration in commands**: `anchor` injects `PORT=<final_port>` (and `NO_COLOR=1`) into each service's environment and replaces `{port}` in the service command string if present. Services are expected to honor `PORT` or `{port}`.
- **Startup readiness**: Services start sequentially in registry order and must start listening on their assigned TCP port within 60 seconds before the next service starts.
- **Safe stopping**: `stop` and `restart` only terminate PIDs recorded in `state.json`. Foreign processes holding a preferred port are never killed automatically during start/stop—`anchor` picks the next free port instead, and foreign processes can only be killed via the explicit **Clear Port** (`c` + `y`) action on the **Ports** screen.
- **Themes**: Supports `warm-mocha`, `catppuccin-mocha`, `gruvbox-dark`, `rose-pine`, and `nord`, stored under `[ui].theme` in `config.toml`.

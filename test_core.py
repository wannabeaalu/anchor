"""Unit tests for core.py (registry, state, config, port detection, and process rules)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import core

SAMPLE_NETSTAT = """
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:3000           0.0.0.0:0              LISTENING       4100
  TCP    127.0.0.1:8000         0.0.0.0:0              LISTENING       5200
  TCP    [::1]:8001             [::]:0                 LISTENING       5201
  TCP    127.0.0.1:5000         127.0.0.1:59001        ESTABLISHED     9999
"""


class RegistryTests(unittest.TestCase):
    def test_add_and_delete_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            anchor_dir = root / "anchor_data"
            proj_dir = root / "my-app"
            proj_dir.mkdir()

            proj = core.ProjectConfig(
                name="my-app",
                path=str(proj_dir),
                services=(
                    core.ServiceConfig(name="api", cwd=".", command="uvicorn app:app --port {port}", port=8000),
                ),
            )
            projects = core.add_project(proj, anchor_dir)
            self.assertEqual(len(projects), 1)
            self.assertEqual(projects[0].name, "my-app")

            reloaded = core.load_registry(anchor_dir)
            self.assertEqual(reloaded, projects)

            # Duplicate project name is rejected.
            with self.assertRaises(core.RegistryError):
                core.add_project(proj, anchor_dir)

            # Delete removes project.
            remaining = core.delete_project("my-app", anchor_dir)
            self.assertEqual(remaining, [])
            self.assertEqual(core.load_registry(anchor_dir), [])

            # Deleting missing project raises RegistryError.
            with self.assertRaises(core.RegistryError):
                core.delete_project("missing", anchor_dir)

    def test_add_rejects_missing_folder_and_invalid_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            anchor_dir = root / "anchor_data"
            missing_dir = root / "does-not-exist"
            proj = core.ProjectConfig(
                name="bad",
                path=str(missing_dir),
                services=(core.ServiceConfig(name="web", cwd=".", command="npm start", port=3000),),
            )
            with self.assertRaises(core.RegistryError):
                core.add_project(proj, anchor_dir)

            anchor_dir.mkdir(parents=True, exist_ok=True)
            core.registry_path(anchor_dir).write_text("{bad json", encoding="utf-8")
            with self.assertRaises(core.RegistryError):
                core.load_registry(anchor_dir)


class ConfigTests(unittest.TestCase):
    def test_config_validation_and_save_theme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            with self.assertRaises(core.ConfigError):
                core.load_config(cfg_path)

            cfg_path.write_text('# header comment\n[ui]\ntheme = "nord"\n', encoding="utf-8")
            cfg = core.load_config(cfg_path)
            self.assertEqual(cfg.ui.theme, "nord")

            core.save_theme("gruvbox-dark", cfg_path)
            text = cfg_path.read_text(encoding="utf-8")
            self.assertIn("# header comment", text)
            self.assertEqual(core.load_config(cfg_path).ui.theme, "gruvbox-dark")

            cfg_path.write_text('[ui]\ntheme = "unknown-theme"\n', encoding="utf-8")
            with self.assertRaises(core.ConfigError):
                core.load_config(cfg_path)


class StateTests(unittest.TestCase):
    def test_state_read_write_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            anchor_dir = Path(tmp) / "anchor_data"
            initial = core.load_state(anchor_dir)
            self.assertEqual(initial, {"projects": {}, "last_action": None})

            core.record_service_state(
                "demo",
                "api",
                pid=4321,
                port=8001,
                preferred_port=8000,
                anchor_dir=anchor_dir,
            )
            core.set_last_action("demo", "start", "Started demo", anchor_dir)

            recs = core.get_project_recorded_services("demo", anchor_dir)
            self.assertEqual(recs["api"]["pid"], 4321)
            self.assertEqual(recs["api"]["port"], 8001)
            self.assertEqual(recs["api"]["preferred_port"], 8000)
            self.assertEqual(core.load_state(anchor_dir)["last_action"]["action"], "start")

            core.clear_project_state("demo", anchor_dir)
            self.assertEqual(core.get_project_recorded_services("demo", anchor_dir), {})

            # Corrupt state.json falls back cleanly instead of crashing.
            core.state_path(anchor_dir).write_text("{corrupt", encoding="utf-8")
            self.assertEqual(core.load_state(anchor_dir), {"projects": {}, "last_action": None})


class PortAndProcessTests(unittest.TestCase):
    def test_netstat_parse_and_next_free_port(self) -> None:
        parsed = core.parse_netstat_listeners(SAMPLE_NETSTAT)
        self.assertEqual(parsed, {3000: 4100, 8000: 5200, 8001: 5201})

        fake_run = subprocess.CompletedProcess(
            args=["netstat", "-ano"], returncode=0, stdout=SAMPLE_NETSTAT, stderr=""
        )
        with patch("core.subprocess.run", return_value=fake_run) as run_mock:
            ls = core.listeners()
            taken = {8002}
            port, bumped = core.pick_next_free_port(8000, taken, ls, check_socket=False)
            self.assertTrue(bumped)
            self.assertEqual(port, 8003)
            # Only netstat was called; taskkill must never be called when choosing a free port.
            self.assertEqual(run_mock.call_count, 1)
            self.assertEqual(run_mock.call_args.args[0], ["netstat", "-ano"])

    def test_port_conflict_and_ownership_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            anchor_dir = Path(tmp) / "anchor_data"
            proj_a = core.ProjectConfig(
                name="proj-a",
                path=tmp,
                services=(
                    core.ServiceConfig(name="web", cwd=".", command="npm run dev", port=3000),
                    core.ServiceConfig(name="api", cwd=".", command="uvicorn app:app", port=8000),
                ),
            )
            proj_b = core.ProjectConfig(
                name="proj-b",
                path=tmp,
                services=(
                    core.ServiceConfig(name="worker", cwd=".", command="python w.py", port=3000),
                    core.ServiceConfig(name="admin", cwd=".", command="python a.py", port=9000),
                ),
            )
            dups = core.find_duplicate_preferred_ports([proj_a, proj_b])
            self.assertEqual(
                dups,
                {3000: [("proj-a", "web"), ("proj-b", "worker")]},
            )

            # Anchor spawned cmd.exe (PID 5000), which spawned python.exe (PID 5200) on port 8000.
            # Port 3000 is held by foreign PID 4100. Port 9000 is free.
            core.record_service_state(
                "proj-a",
                "api",
                pid=5000,
                port=8000,
                preferred_port=8000,
                anchor_dir=anchor_dir,
            )
            fake_table = {
                5000: (1, "cmd.exe"),
                5200: (5000, "python.exe"),
                4100: (1, "node.exe"),
            }
            fake_run = subprocess.CompletedProcess(
                args=["netstat", "-ano"], returncode=0, stdout=SAMPLE_NETSTAT, stderr=""
            )
            with (
                patch("core.subprocess.run", return_value=fake_run),
                patch("core.proc_table", return_value=fake_table),
            ):
                rows = core.inspect_all_ports([proj_a, proj_b], anchor_dir)

            by_key = {(r.project, r.service): r for r in rows}
            self.assertEqual(by_key[("proj-a", "web")].status, "held by other")
            self.assertEqual(by_key[("proj-a", "web")].pid, 4100)
            self.assertEqual(by_key[("proj-a", "api")].status, "held by anchor")
            self.assertEqual(by_key[("proj-a", "api")].pid, 5200)
            self.assertEqual(by_key[("proj-b", "admin")].status, "free")

    def test_stop_kills_only_state_pids_and_clear_port_kills_foreign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            anchor_dir = Path(tmp) / "anchor_data"
            proj = core.ProjectConfig(
                name="demo",
                path=tmp,
                services=(core.ServiceConfig(name="web", cwd=".", command="npm dev", port=3000),),
            )
            # Only PID 7777 is recorded in state.json; PID 4100 is a foreign process on port 3000.
            core.record_service_state(
                "demo",
                "web",
                pid=7777,
                port=3001,
                preferred_port=3000,
                anchor_dir=anchor_dir,
            )
            fake_table = {7777: (1, "cmd.exe"), 4100: (1, "node.exe")}
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd == ["netstat", "-ano"]:
                    return subprocess.CompletedProcess(cmd, 0, stdout=SAMPLE_NETSTAT, stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="SUCCESS", stderr="")

            with (
                patch("core.subprocess.run", side_effect=fake_run),
                patch("core.proc_table", return_value=fake_table),
                patch("core.wait_port_released", return_value=True),
            ):
                core.stop_project(proj, anchor_dir)

            taskkill_calls = [c for c in calls if c[0] == "taskkill"]
            self.assertEqual(taskkill_calls, [["taskkill", "/PID", "7777", "/T", "/F"]])

            # Explicit Clear Port kills the foreign PID from netstat.
            calls.clear()
            with (
                patch("core.subprocess.run", side_effect=fake_run),
                patch("core.wait_port_released", return_value=True),
            ):
                ok, msg = core.clear_foreign_port(3000, anchor_dir)
            self.assertTrue(ok)
            self.assertIn("4100", msg)
            self.assertIn(["taskkill", "/PID", "4100", "/T", "/F"], calls)


if __name__ == "__main__":
    unittest.main()

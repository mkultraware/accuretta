# SPDX-License-Identifier: AGPL-3.0-only
"""Local security overview service.

It owns the saved scans, what has been seen before, what the user allowed, bounded
investigations, the scheduled scan loop, the process watchlist and the ledger of
notifications. accuretta/security/overview_rules.py judges the findings. Reading the
PC, stopping a server and the language model are injected by the bridge, so this
module never gains access to the agent runtime or its tools.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from accuretta.security import overview_rules as rules


_SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_RISK_STATES = ("quiet", "review", "elevated", "critical")

# Bump when the rules change what a saved scan means: an older scan is not shown,
# the next one replaces it.
_RULES_VERSION = 3

_WATCH_WHEN_VALUES = {"running", "network", "new_listener", "unsigned", "outside_hours"}

# What each source is called while it is read and in the list of what was checked.
_SOURCES = {
    "protection": ("Virus protection and firewall", "PROTECTION"),
    "servers": ("Listening programs", "SERVERS"),
    "network": ("Network connections", "NETWORK"),
    "system": ("Windows event log", "EVENTS"),
    "application": ("Crashes", "CRASHES"),
    "security": ("Sign-ins", "SIGN-INS"),
    "persistence": ("Startup programs", "STARTUP"),
    "processes": ("Running programs", "PROGRAMS"),
    "commands": ("Agent commands", "COMMANDS"),
    "actions": ("Accuretta activity log", "LOG"),
}


def _now() -> int:
    return int(time.time())


def _bounded(value: Any, limit: int = 500) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _fingerprint(*parts: Any) -> str:
    raw = "|".join(str(part or "").strip().lower() for part in parts)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _normalize_entity(value: Any) -> str:
    text = str(value or "").strip().strip('"\'')
    if not text:
        return ""
    return re.sub(r"/+", r"\\", text).lower()[:500]


class _Ledger:
    """What earlier scans saw, and since when. Everything the first scan finds counts
    as there from the start, so a new install doesn't call the whole PC new."""

    def __init__(self, rows: dict[str, tuple[int, bool]], now: int) -> None:
        self._rows, self._now = dict(rows), now
        self._first_scan: dict[str, bool] = {}
        self.touched: dict[str, tuple[int, bool]] = {}

    def note(self, key: str) -> dict:
        area = key.split("|", 1)[0]
        first_scan = self._first_scan.setdefault(area, f"area|{area}" not in self._rows)
        key = _normalize_entity(key)
        known = self.touched.get(key) or self._rows.get(key) or (self._now, first_scan)
        self.touched[key] = known
        self.touched[f"area|{area}"] = self._rows.get(f"area|{area}") or (self._now, True)
        return {"first": known[0], "baseline": known[1]}


class SecurityOverviewService:
    """Thread-safe facade for security scans, what they found and what was done about it."""

    def __init__(
        self,
        db_path: Path,
        collectors: dict[str, Callable[[], dict]],
        summarizer: Callable[[str, dict], dict | None] | None = None,
        model_busy: Callable[[], bool] | None = None,
        model_ready: Callable[[], bool] | None = None,
        emit: Callable[[dict], None] | None = None,
        notifier: Callable[[dict], None] | None = None,
        env_info: Callable[[], dict] | None = None,
        server_stopper: Callable[[int, int], dict] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.collectors = dict(collectors)
        self.summarizer = summarizer
        self.model_busy = model_busy or (lambda: False)
        self.model_ready = model_ready or (lambda: True)
        self.emit = emit or (lambda _event: None)
        self.notifier = notifier
        self.env_info = env_info or (lambda: {})
        self.server_stopper = server_stopper
        self._notify_threshold = "medium"
        self._state_lock = threading.RLock()
        self._scan_thread: threading.Thread | None = None
        self._scan_state = {"status": "idle", "stage": "", "started_at": None, "error": ""}
        self._attention = {"updated": None, "alerts": []}
        self._schedule_seconds = 0
        self._next_scheduled: int | None = None
        self._scheduler_thread: threading.Thread | None = None
        self._scheduler_stop = threading.Event()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _db(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _init_db(self) -> None:
        with self._db() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS whitelist (
                    id TEXT PRIMARY KEY,
                    entity_key TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    behaviors_json TEXT NOT NULL DEFAULT '[]',
                    created_at INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS investigations (
                    id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    alert_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scans_created ON scans(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_investigations_created ON investigations(created_at DESC);
                CREATE TABLE IF NOT EXISTS alert_filters (
                    id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    match_key TEXT NOT NULL,
                    label TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(mode, match_key)
                );
                CREATE TABLE IF NOT EXISTS process_watchlist (
                    id TEXT PRIMARY KEY,
                    process_key TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL,
                    conditions_json TEXT NOT NULL DEFAULT '{}',
                    created_at INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id TEXT NOT NULL UNIQUE,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS seen (
                    entity TEXT PRIMARY KEY,
                    first_seen INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL,
                    baseline INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS opinions (
                    id TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(whitelist)").fetchall()}
            if "behaviors_json" not in columns:
                db.execute("ALTER TABLE whitelist ADD COLUMN behaviors_json TEXT NOT NULL DEFAULT '[]'")
            if not db.execute("SELECT 1 FROM seen LIMIT 1").fetchone():
                self._seed_seen(db)

    @staticmethod
    def _seed_seen(db: sqlite3.Connection) -> None:
        """Take "since when" from the scans saved before there was a ledger."""
        areas = {"persistence": "startup", "system": "installed", "security": "installed"}
        first: dict[str, tuple[int, int]] = {}
        for row in db.execute("SELECT created_at, payload_json FROM scans ORDER BY id").fetchall():
            try:
                alerts = json.loads(row["payload_json"]).get("alerts_all") or []
            except Exception:
                continue
            for alert in alerts:
                area, entity = areas.get(str(alert.get("source"))), str(alert.get("entity_key") or "")
                if not area or not entity:
                    continue
                if area == "installed":
                    entity = entity.removeprefix("path:")
                key = _normalize_entity(f"{area}|{entity}")
                first[key] = (first.get(key, (row["created_at"], 0))[0], row["created_at"])
        db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?, ?, 0)",
                       [(key, since, last) for key, (since, last) in first.items()])

    def _ledger(self, now: int) -> _Ledger:
        with self._db() as db:
            rows = db.execute("SELECT entity, first_seen, baseline FROM seen").fetchall()
        return _Ledger({r["entity"]: (r["first_seen"], bool(r["baseline"])) for r in rows}, now)

    def _save_ledger(self, ledger: _Ledger, now: int) -> None:
        with self._db() as db:
            db.executemany(
                "INSERT INTO seen VALUES (?, ?, ?, ?) ON CONFLICT(entity) DO UPDATE SET last_seen=excluded.last_seen",
                [(key, first, now, int(baseline)) for key, (first, baseline) in ledger.touched.items()])
            db.execute("DELETE FROM seen WHERE last_seen < ? AND entity NOT LIKE 'area|%'", (now - 120 * rules.DAY,))

    def _latest_raw(self) -> dict | None:
        with self._db() as db:
            row = db.execute(
                "SELECT payload_json FROM scans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row["payload_json"])
            return payload if isinstance(payload, dict) and payload.get("rules") == _RULES_VERSION else None
        except Exception:
            return None

    def _whitelist_rows(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, entity_key, label, reason, behaviors_json, created_at, last_seen "
                "FROM whitelist ORDER BY created_at DESC"
            ).fetchall()
        out = []
        for row in rows:
            value = dict(row)
            try:
                value["behaviors"] = json.loads(value.pop("behaviors_json") or "[]")
            except Exception:
                value["behaviors"] = []
            out.append(value)
        return out

    def _investigation_rows(self, limit: int = 20) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT payload_json FROM investigations ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        out = []
        for row in rows:
            try:
                value = json.loads(row["payload_json"])
                if isinstance(value, dict):
                    out.append(value)
            except Exception:
                continue
        return out

    @staticmethod
    def _action_key(row: dict, occurrence: bool = False) -> str:
        fields = [row.get(key) for key in ("tool", "status", "target", "args_sha256", "result_sha256")]
        if occurrence:
            fields.append(row.get("t"))
        return _fingerprint(*fields)

    def _alert_filters(self) -> list[dict]:
        with self._db() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM alert_filters ORDER BY created_at DESC, id"
            ).fetchall()]

    def filter_alert(self, alert_id: str, mode: str) -> dict:
        if mode not in {"dismiss", "ignore"}:
            return {"ok": False, "error": "Choose dismiss or ignore."}
        alert = next((item for item in self.get_overview().get("alerts", [])
                      if item.get("id") == alert_id), None)
        if not alert or alert.get("source") != "accuretta" or alert.get("kind") != "action_failures":
            return {"ok": False, "error": "Only recorded Accuretta tool errors can be dismissed here."}
        with self._db() as db:
            for row in alert.get("evidence", []):
                key = self._action_key(row, occurrence=mode == "dismiss")
                label = _bounded(f"{row.get('tool') or 'Tool'}: {row.get('status') or 'error'}"
                                 f" · {row.get('target') or 'local action'}", 350)
                db.execute("INSERT OR IGNORE INTO alert_filters VALUES (?, ?, ?, ?, ?)",
                           (f"filter-{mode}-{key}", mode, key, label, _now()))
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    def remove_alert_filter(self, filter_id: str) -> dict:
        with self._db() as db:
            removed = db.execute("DELETE FROM alert_filters WHERE id = ?", (filter_id,)).rowcount
        if not removed:
            return {"ok": False, "error": "Filter not found."}
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    def scan_state(self) -> dict:
        with self._state_lock:
            return copy.deepcopy(self._scan_state)

    def refresh(self) -> dict:
        with self._state_lock:
            if self._scan_state["status"] == "scanning" and self._scan_thread and self._scan_thread.is_alive():
                return {"started": False, **self._scan_state}
            self._scan_state = {
                "status": "scanning",
                "stage": "Starting scan",
                "started_at": _now(),
                "error": "",
                "done": [],
                "total": len(self.collectors),
            }
            self._scan_thread = threading.Thread(
                target=self._scan_worker,
                name="security-overview-scan",
                daemon=True,
            )
            self._scan_thread.start()
        self.emit({"type": "security:update", "status": "scanning"})
        return {"started": True, **self.scan_state()}

    def _set_stage(self, stage: str, word: str = "") -> None:
        with self._state_lock:
            self._scan_state["stage"], self._scan_state["word"] = stage, word
        self.emit({"type": "security:update", "status": "scanning", "stage": stage})

    @staticmethod
    def _found(name: str, value: dict) -> int:
        """How many things a source had to look through, for the count on the page."""
        if name == "network":
            return int(value.get("tcp_count") or 0)
        for key in ("servers", "events", "all_entries", "processes", "entries", "antivirus"):
            if isinstance(value.get(key), list):
                return len(value[key])
        return 0

    # ---- scheduled scans ---------------------------------------------------

    def set_schedule(self, seconds: int) -> None:
        """Set the scheduled-scan cadence. 0 disables scheduled scans."""
        try:
            seconds = int(seconds)
        except (TypeError, ValueError):
            seconds = 0
        with self._state_lock:
            self._schedule_seconds = max(0, seconds)
            self._next_scheduled = _now() + self._schedule_seconds if self._schedule_seconds > 0 else None

    def schedule_seconds(self) -> int:
        with self._state_lock:
            return int(self._schedule_seconds)

    def start_scheduler(self) -> None:
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._scheduler_stop.clear()
        with self._state_lock:
            if self._schedule_seconds > 0 and self._next_scheduled is None:
                self._next_scheduled = _now() + self._schedule_seconds
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="security-overview-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._scheduler_stop.set()

    def _scheduler_loop(self) -> None:
        while not self._scheduler_stop.wait(timeout=5.0):
            with self._state_lock:
                interval = int(self._schedule_seconds)
                due = self._next_scheduled
            if interval <= 0 or due is None:
                continue
            if _now() < due:
                continue
            with self._state_lock:
                if self._scan_thread and self._scan_thread.is_alive():
                    self._next_scheduled = _now() + interval
                    continue
                self._next_scheduled = _now() + interval
            try:
                self.refresh()
            except Exception:
                continue

    def _scan_worker(self) -> None:
        sources: dict[str, dict] = {}
        saved = False
        try:
            for name, collector in self.collectors.items():
                label, word = _SOURCES.get(name, (name.capitalize(), name.upper()))
                self._set_stage(label, word)
                started = time.monotonic()
                try:
                    value = collector()
                    if not isinstance(value, dict):
                        value = {"error": "collector returned an invalid response"}
                except Exception as exc:
                    value = {"error": _bounded(exc, 300)}
                value["duration_ms"] = int((time.monotonic() - started) * 1000)
                sources[name] = value
                with self._state_lock:
                    self._scan_state["done"].append(
                        {"source": name, "label": label, "word": word, "ok": not value.get("error"), "found": self._found(name, value)})

            self._set_stage("Analyzing results", "CHECKING")
            snapshot = self._build_snapshot(sources)
            self._add_opinions(snapshot["alerts_all"])

            public = self._public_snapshot(snapshot)
            before = self._latest_raw() or {}
            if public["alerts"] and before.get("model_summary") and before.get("summary_hash") == public["evidence_hash"]:
                snapshot["model_summary"] = before["model_summary"]      # nothing changed: same words
                snapshot["summary_hash"] = public["evidence_hash"]
            elif public["alerts"] and self.summarizer and not self.model_busy():
                self._set_stage("Generating summary", "CHECKING")
                summary = self.summarizer("overview", self._summary_digest(public))
                if isinstance(summary, dict):
                    snapshot["model_summary"] = self._clean_summary(summary)
                    snapshot["summary_hash"] = public["evidence_hash"]
            elif public["alerts"] and self.model_busy():
                snapshot["summary_deferred"] = True

            with self._db() as db:
                db.execute(
                    "INSERT INTO scans(created_at, payload_json) VALUES (?, ?)",
                    (snapshot["generated_at"], json.dumps(snapshot, ensure_ascii=False)),
                )
                db.execute(
                    "DELETE FROM scans WHERE id NOT IN (SELECT id FROM scans ORDER BY id DESC LIMIT 120)"
                )
            # Recompute after the model summary landed so the attention payload
            # carries the LLM's final overview, not the fallback summary.
            public = self._public_snapshot(snapshot)
            fresh = self._notify_notable(public)
            with self._state_lock:
                # "done" stays, so the page can show the last sources it had not come to yet
                self._scan_state = {
                    "status": "idle",
                    "stage": "",
                    "started_at": None,
                    "error": "",
                    "done": self._scan_state.get("done") or [],
                    "total": self._scan_state.get("total") or 0,
                }
            saved = True
            self.emit({"type": "security:update", "status": "ready"})
            if fresh:
                self.emit({"type": "security:attention", "status": "attention"})
                if self.notifier:
                    self.notifier({"alerts": fresh, "summary": public.get("summary") or {},
                                   "risk": public.get("risk") or {}})
        except Exception as exc:
            if saved:
                return                                  # only telling Discord failed; a new scan may be on
            with self._state_lock:
                self._scan_state = {
                    "status": "error",
                    "stage": "",
                    "started_at": None,
                    "error": _bounded(exc, 400),
                }
            self.emit({"type": "security:update", "status": "error"})

    def _alert(
        self,
        source: str,
        kind: str,
        severity: str,
        title: str,
        detail: str,
        entity_key: str,
        entity_label: str,
        evidence: list[dict] | None = None,
        first_seen: str = "",
        stable: str = "",
    ) -> dict:
        evidence = list(evidence or [])[:12]
        stable = _fingerprint(source, kind, entity_key, stable or title)
        normalized_entity = _normalize_entity(entity_key) or f"alert:{stable}"
        return {
            "id": f"sec-{stable}",
            "source": source,
            "kind": kind,
            "severity": severity if severity in _SEVERITY_RANK else "info",
            "title": _bounded(title, 140),
            "detail": _bounded(detail, 700),
            "entity_key": normalized_entity,
            "entity_label": _bounded(entity_label or title, 180),
            "whitelistable": normalized_entity.startswith(("path:", "process:", "persistence:", "server:")),
            "first_seen": _bounded(first_seen, 40),
            "evidence": evidence,
        }

    def _from_finding(self, item: dict) -> dict:
        row = self._alert(item["source"], item["kind"], item["severity"], item["title"], item["detail"],
                          item["entity_key"], item["entity_label"], item["evidence"], item["first_seen"], item["stable"])
        row["reason"] = _bounded(item.get("reason"), 240)
        for key in ("chat_id", "chat_title", "server", "command"):
            if item.get(key):
                row[key] = item[key]
        return row

    @staticmethod
    def _dedupe_alerts(alerts: list[dict]) -> list[dict]:
        unique: dict[str, dict] = {}
        for alert in alerts:
            current = unique.get(alert["id"])
            if not current or _SEVERITY_RANK[alert["severity"]] > _SEVERITY_RANK[current["severity"]]:
                unique[alert["id"]] = alert
        return sorted(
            unique.values(),
            key=lambda item: (_SEVERITY_RANK[item["severity"]], item.get("first_seen", "")),
            reverse=True,
        )

    # ---- process watchlist ---------------------------------------------------

    def _watchlist_rows(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, process_key, label, conditions_json, created_at, last_seen, enabled "
                "FROM process_watchlist ORDER BY created_at DESC"
            ).fetchall()
        out = []
        for row in rows:
            value = dict(row)
            try:
                value["conditions"] = json.loads(value.pop("conditions_json") or "{}")
            except Exception:
                value["conditions"] = {}
            if not isinstance(value["conditions"], dict):
                value["conditions"] = {}
            value["enabled"] = bool(value.get("enabled", 1))
            out.append(value)
        return out

    def add_process_watch(
        self,
        process_key: str,
        label: str = "",
        conditions: dict | None = None,
        acknowledge_compute: bool = False,
    ) -> dict:
        """Watch one specific process (Task-Manager-style pick).

        process_key is "name:<exe name>" or "path:<full path>". conditions:
        {"when": ["running"|"network"|"new_listener"|"unsigned"|"outside_hours"],
         "hours": {"start": 0-23, "end": 0-23}, "severity": "low|medium|high"}
        """
        key = _bounded(process_key, 520).strip().lower()
        if not key or ":" not in key:
            return {"ok": False, "error": "Pick a process name or path to watch."}
        kind, _, target = key.partition(":")
        if kind not in {"name", "path"} or not target.strip():
            return {"ok": False, "error": "Watch keys must be name: or path: based."}
        if not acknowledge_compute:
            return {"ok": False, "error": "Confirm the performance disclaimer to enable background monitoring."}
        conds = conditions if isinstance(conditions, dict) else {}
        when = [w for w in (conds.get("when") or ["running"]) if w in _WATCH_WHEN_VALUES] or ["running"]
        hours = conds.get("hours") if isinstance(conds.get("hours"), dict) else None
        severity = str(conds.get("severity") or "medium").lower()
        clean = {"when": when, "severity": severity if severity in _SEVERITY_RANK and severity != "info" else "medium"}
        if "outside_hours" in when and hours:
            try:
                clean["hours"] = {"start": max(0, min(23, int(hours.get("start")))),
                                  "end": max(0, min(23, int(hours.get("end"))))}
            except (TypeError, ValueError):
                clean.pop("hours", None)
                when = [w for w in when if w != "outside_hours"] or ["running"]
                clean["when"] = when
        watch_id = f"watch-{_fingerprint(key)}"
        now = _now()
        with self._db() as db:
            db.execute(
                "INSERT INTO process_watchlist(id, process_key, label, conditions_json, created_at, last_seen, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, 1) "
                "ON CONFLICT(process_key) DO UPDATE SET label=excluded.label, "
                "conditions_json=excluded.conditions_json, last_seen=excluded.last_seen, enabled=1",
                (
                    watch_id,
                    key,
                    _bounded(label or target, 180),
                    json.dumps(clean, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "watch_id": watch_id, "overview": self.get_overview()}

    def remove_process_watch(self, watch_id: str) -> dict:
        with self._db() as db:
            removed = db.execute(
                "DELETE FROM process_watchlist WHERE id = ?", (str(watch_id),)
            ).rowcount
        if not removed:
            return {"ok": False, "error": "Watchlist entry not found."}
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    @staticmethod
    def _hour_outside_window(hours: dict) -> bool:
        try:
            start = int(hours.get("start"))
            end = int(hours.get("end"))
        except (TypeError, ValueError, AttributeError):
            return False
        if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
            return False
        hour = time.localtime().tm_hour
        if start < end:                      # allowed window [start, end)
            return hour < start or hour >= end
        return hour < start and hour >= end  # wrap-around window, e.g. 23 -> 07

    def _watchlist_alerts(self, sources: dict) -> list[dict]:
        rows = [row for row in self._watchlist_rows() if row.get("enabled")]
        if not rows:
            return []
        processes = (sources.get("processes") or {}).get("processes") or []
        net_by_name: dict[str, dict] = {}
        for item in (sources.get("network") or {}).get("process_details") or []:
            if isinstance(item, dict) and item.get("process"):
                net_by_name[str(item.get("process")).lower()] = item
        added_udp = [str(sig) for sig in ((sources.get("network") or {}).get("comparison") or {}).get("added_udp") or []]
        alerts: list[dict] = []
        now_stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        for row in rows:
            key = str(row.get("process_key") or "")
            kind, _, target = key.partition(":")
            target = target.strip().lower()
            if not target:
                continue
            matches = []
            for process in processes:
                if not isinstance(process, dict):
                    continue
                name = str(process.get("name") or "").strip().lower()
                path = str(process.get("path") or "").strip().lower()
                if (kind == "name" and name == target) or (kind == "path" and path == target):
                    matches.append(process)
            if not matches:
                continue
            name = str(matches[0].get("name") or target)
            conds = row.get("conditions") or {}
            when = conds.get("when") or ["running"]
            triggered: list[str] = []
            evidence: list[dict] = []
            if "running" in when:
                triggered.append("running")
            for match in matches[:2]:
                evidence.append({
                    "pid": match.get("pid"),
                    "name": name,
                    "path": _bounded(match.get("path"), 260),
                    "cmdline": _bounded(match.get("cmdline"), 300),
                })
            net = net_by_name.get(name.lower())
            if "network" in when and net and int(net.get("connections") or 0) > 0:
                triggered.append(f"{rules.plural(int(net.get('connections') or 0), 'active network connection')}")
                evidence.append({
                    "name": name,
                    "connections": int(net.get("connections") or 0),
                    "signed": net.get("signed"),
                    "path": _bounded(net.get("path"), 260),
                })
            if "unsigned" in when and net and net.get("signed") is False:
                triggered.append("unsigned")
            if "new_listener" in when and any(sig.split("|")[0].strip().lower() == name.lower() for sig in added_udp):
                triggered.append("started listening for connections")
            if "outside_hours" in when and conds.get("hours") and self._hour_outside_window(conds["hours"]):
                start = conds["hours"].get("start")
                end = conds["hours"].get("end")
                triggered.append(f"running outside {int(start):02d}:00-{int(end):02d}:00")
            if not triggered:
                continue
            severity = str(conds.get("severity") or "medium").lower()
            alerts.append(self._alert(
                "watchlist", "watched_process",
                severity if severity in _SEVERITY_RANK else "medium",
                f"Watched program: {name}",
                "Conditions met: " + ", ".join(triggered) + ".",
                f"watch:{key}", name or target, evidence, now_stamp,
            ))
        return alerts

    # ---- a second opinion on commands -----------------------------------------

    @staticmethod
    def _confidence_score(value: Any) -> int:
        """Map a model-provided confidence (0.85, 85 or "high") to 0-100."""
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value) * 100 if 0 < float(value) <= 1 else float(value)
            return max(0, min(100, round(number)))
        word = str(value or "").strip().lower()
        if word in {"high", "certain", "very_likely"}:
            return 85
        if word in {"medium", "moderate", "likely"}:
            return 65
        if word in {"low", "unlikely"}:
            return 35
        return 0

    def _add_opinions(self, alerts: list[dict]) -> None:
        """Let the local model add a line to the commands the rules already flagged. Its
        word changes no severity: it reads text an attacker may have written. An opinion
        is kept, so the same command isn't read again at every scan."""
        rows = [a for a in alerts if a.get("source") == "commands"
                and a.get("severity") in ("low", "medium", "high")][:6]
        if not rows:
            return
        with self._db() as db:
            for row in rows:
                saved = db.execute("SELECT payload_json FROM opinions WHERE id = ?", (row["id"],)).fetchone()
                if saved:
                    row.update(json.loads(saved["payload_json"]))
        open_rows = [row for row in rows if "opinion" not in row]
        if not open_rows or not self.summarizer or self.model_busy():
            return
        self._set_stage("Reviewing agent commands", "COMMANDS")
        value = self.summarizer("command_review", {"window_hours": 24, "commands": [
            {"id": f"cmd-{index:02d}", "command": str(row.get("command") or "")[:420]}
            for index, row in enumerate(open_rows)]})
        verdicts = value.get("verdicts") if isinstance(value, dict) else None
        if not isinstance(verdicts, list):
            return
        by_id = {str(v.get("id")): v for v in verdicts if isinstance(v, dict)}
        with self._db() as db:
            for index, row in enumerate(open_rows):
                verdict = by_id.get(f"cmd-{index:02d}")
                if not verdict:
                    continue
                opinion = {
                    "opinion": _bounded(verdict.get("reason") or verdict.get("summary"), 300),
                    "confidence": self._confidence_score(verdict.get("confidence")),
                    "injection": verdict.get("injection") is True,
                }
                row.update(opinion)
                db.execute("INSERT OR REPLACE INTO opinions VALUES (?, ?, ?)",
                           (row["id"], _now(), json.dumps(opinion, ensure_ascii=False)))
            db.execute("DELETE FROM opinions WHERE created_at < ?", (_now() - 30 * rules.DAY,))

    # ---- notable-alert notifications -------------------------------------------

    @staticmethod
    def _attention_view(alert: dict) -> dict:
        return {
            "id": alert.get("id"),
            "severity": alert.get("severity"),
            "title": alert.get("title"),
            "detail": alert.get("detail"),
            "entity_label": alert.get("entity_label"),
            "confidence": alert.get("confidence"),
            "injection": alert.get("injection"),
            "source": alert.get("source"),
        }

    def attention_open(self, alert_id: str) -> bool:
        with self._state_lock:
            return any(item.get("id") == alert_id for item in (self._attention or {}).get("alerts", []))

    def acknowledge_attention(self) -> dict:
        with self._state_lock:
            had = bool((self._attention or {}).get("alerts"))
            self._attention = {"updated": _now(), "alerts": []}
        if had:
            self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    def _notify_notable(self, public: dict) -> list[dict]:
        """The NEW alerts that cross the notification threshold; they go in the popup.

        Deduped by alert id in the notifications ledger so re-scans never spam the
        user about the same finding twice. One that was gone for a day counts as new
        when it comes back. A finding that is no longer open leaves the popup.
        """
        still_open = {item.get("id") for item in public.get("alerts", [])}
        with self._state_lock:
            shown = self._attention.get("alerts") or []
            self._attention["alerts"] = [item for item in shown if item.get("id") in still_open]
        with self._db() as db:
            db.executemany("UPDATE notifications SET created_at = ? WHERE alert_id = ?",
                           [(_now(), alert_id) for alert_id in still_open])
            db.execute("DELETE FROM notifications WHERE created_at < ?", (_now() - rules.DAY,))
        threshold = _SEVERITY_RANK.get(str(self._notify_threshold or "medium").lower(), 2)
        notable = [
            item for item in public.get("alerts", [])
            if _SEVERITY_RANK.get(item.get("severity"), 0) >= threshold
        ]
        if not notable:
            return []
        fresh: list[dict] = []
        with self._db() as db:
            for alert in notable:
                seen = db.execute(
                    "SELECT 1 FROM notifications WHERE alert_id = ?", (alert["id"],)
                ).fetchone()
                if not seen:
                    db.execute(
                        "INSERT OR IGNORE INTO notifications(alert_id, created_at) VALUES (?, ?)",
                        (alert["id"], _now()),
                    )
                    fresh.append(alert)
            db.execute("DELETE FROM notifications WHERE id NOT IN (SELECT id FROM notifications ORDER BY id DESC LIMIT 500)")
        if fresh:
            with self._state_lock:
                self._attention = {
                    "updated": _now(),
                    "alerts": [self._attention_view(alert) for alert in fresh[:6]],
                }
        return fresh

    def set_notify_threshold(self, value: str) -> None:
        word = str(value or "").strip().lower()
        self._notify_threshold = word if word in _SEVERITY_RANK else "medium"

    @staticmethod
    def _coverage(sources: dict[str, dict]) -> list[dict]:
        out: list[dict] = []
        for name, data in sources.items():
            access = str(data.get("access") or "").lower()
            if data.get("error"):
                state, note = "error", _bounded(data.get("error"), 220)
            elif access == "denied":
                state, note = "limited", "Requires administrator rights."
            elif access == "error":
                state, note = "limited", "Windows could not read this log."
            else:
                state, note = "available", ""
            out.append({"source": name, "label": _SOURCES.get(name, (name.capitalize(), ""))[0], "state": state,
                        "note": note, "duration_ms": int(data.get("duration_ms") or 0)})
        return out

    @staticmethod
    def _model_moments(sources: dict[str, dict], judged: list[dict]) -> list[dict]:
        """What models and Accuretta itself did, for the list of recent events (Defender items: 7 days)."""
        out: list[dict] = []
        commands = sources.get("commands") or {}

        def stamp(ms: Any) -> str:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ms or 0) / 1000))

        words = {"files": "Agent started a file server", "app": "Agent started a web app",
                 "tunnel": "Agent opened an internet tunnel"}
        for entry in commands.get("entries") or []:
            if isinstance(entry, dict) and entry.get("starts") in words and entry.get("ok") is not False:
                port = int(entry.get("port") or 0)
                out.append({"label": words[entry["starts"]] + (f" on port {port}" if port else ""),
                            "time": stamp(entry.get("ts")), "chat_id": entry.get("chat_id"),
                            "chat_title": entry.get("chat_title"),
                            "record": {"command": entry.get("command"), "port": port, "tool": entry.get("tool")}})
        for row in commands.get("blocked") or []:
            if isinstance(row, dict):
                out.append({"label": f"Command blocked: {row.get('why') or 'potentially dangerous'}",
                            "time": stamp(int(row.get("t") or 0) * 1000), "chat_id": row.get("chat_id"),
                            "chat_title": row.get("chat_title"), "record": {"stopped_because": row.get("why")}})
        for item in judged:
            if item["source"] == "commands" and item["severity"] == "known" and item.get("reason") == "Approved by you.":
                out.append({"label": item["title"].replace("Agent ran a command", "You approved a command", 1), "time": item["first_seen"],
                            "detail": item.get("command") or "", "chat_id": item.get("chat_id"),
                            "chat_title": item.get("chat_title"), "record": {"command": item.get("command")}})
        for row in (sources.get("protection") or {}).get("detections") or []:
            if isinstance(row, dict) and row.get("handled") is not False:
                out.append({"label": f"Threat blocked by Windows Defender: {row.get('name') or 'unknown threat'}",
                            "time": str(row.get("time") or ""), "source": "protection", "record": row})
        return out

    def _build_snapshot(self, sources: dict[str, dict]) -> dict:
        now = _now()
        events: list[dict] = []
        for log_name in ("system", "application", "security"):
            for event in sources.get(log_name, {}).get("events") or []:
                if isinstance(event, dict):
                    events.append({
                        "source": log_name, "event_id": int(event.get("event_id") or 0),
                        "time": _bounded(event.get("time"), 40), "provider": _bounded(event.get("provider"), 120),
                        "details": _bounded(event.get("details"), 900),
                    })

        ledger = self._ledger(now)
        network, persistence = sources.get("network", {}), sources.get("persistence", {})
        identity = {str(p.get("path") or "").lower(): p for p in network.get("process_details") or [] if p.get("path")}
        for row in (sources.get("servers") or {}).get("servers") or []:
            about = identity.get(str(row.get("path") or "").lower()[:160]) or {}
            row.setdefault("signed", about.get("signed"))
            row.setdefault("label", about.get("description") or "")
        judged = [
            *rules.judge_protection(sources.get("protection") or {}),
            *rules.judge_servers(sources.get("servers") or {}, ledger.note, now),
            *rules.judge_commands((sources.get("commands") or {}).get("entries") or [], now),
            *rules.judge_startup(persistence, ledger.note, now),
            *rules.judge_programs(network, ledger.note, now),
            *rules.judge_events(events, ledger.note, now),
        ]
        self._save_ledger(ledger, now)

        # Agent tool failures are agent health, not system security: they stay out.
        alerts = [self._from_finding(item) for item in judged if item["severity"] != "known"]
        alerts.extend(self._watchlist_alerts(sources))
        known = {row["id"]: row for row in (self._from_finding(i) for i in judged if i["severity"] == "known")}
        timeline = rules.build_timeline(events, self._model_moments(sources, judged), now)
        for row in timeline:
            row["id"] = f"day-{_fingerprint(row['label'])}"
        return {
            "rules": _RULES_VERSION,
            "generated_at": now,
            "window_hours": 24,
            "platform": "windows" if any(name in sources for name in ("system", "network")) else "unknown",
            "coverage": self._coverage(sources),
            "alerts_all": self._dedupe_alerts(alerts)[:100],
            "known": list(known.values())[:60],
            "timeline": timeline,
            "source_counts": {
                "windows_events": len(events),
                "tcp_connections": int(network.get("tcp_count") or 0),
                "udp_listeners": int(network.get("udp_count") or 0),
                "persistence_items": len(persistence.get("all_entries") or []),
                "running_processes": int((sources.get("processes") or {}).get("count") or 0),
                "agent_commands": len((sources.get("commands") or {}).get("entries") or []),
                "action_records": len((sources.get("actions") or {}).get("entries") or []),
            },
        }

    def _risk_for(self, alerts: list[dict], known: list[dict] | None = None) -> dict:
        highest = max((_SEVERITY_RANK.get(item.get("severity"), 0) for item in alerts), default=0)
        headline, detail = rules.situation(alerts, known or [])
        return {"state": _RISK_STATES[min(highest, 3)], "headline": headline, "detail": detail, "highest_rank": highest}

    def _public_snapshot(self, raw: dict) -> dict:
        public = copy.deepcopy(raw)
        whitelist = self._whitelist_rows()
        allowed = {row["entity_key"]: set(row.get("behaviors") or []) for row in whitelist}
        all_alerts = public.pop("alerts_all", [])
        filters = self._alert_filters()
        dropped_kinds = {"action_failures"}  # agent-health, never system security
        all_alerts = [
            item for item in all_alerts
            if not (item.get("source") == "accuretta" and str(item.get("kind")) in dropped_kinds)
        ]
        public["alert_filters"] = filters
        def is_allowed(item: dict) -> bool:
            behaviors = allowed.get(item.get("entity_key"))
            return bool(behaviors and item.get("kind") in behaviors)
        alerts = [item for item in all_alerts if not is_allowed(item)]
        hidden = [item for item in all_alerts if is_allowed(item)]
        for row in public.get("timeline") or []:
            row.pop("evidence", None)           # for the model that looks into it, not for the page
        public["alerts"] = alerts
        public["whitelisted_activity"] = hidden
        public["whitelist"] = whitelist
        public.setdefault("known", [])
        public["risk"] = self._risk_for(alerts, public["known"])
        public["metrics"] = {
            "open_alerts": len(alerts),
            "hidden_alerts": len(hidden),
            "coverage_available": sum(1 for item in public.get("coverage", []) if item.get("state") == "available"),
            "coverage_total": len(public.get("coverage", [])),
            **public.get("source_counts", {}),
        }
        digest_source = [
            (item.get("id"), item.get("severity")) for item in alerts
        ] + [(item.get("source"), item.get("state")) for item in public.get("coverage", [])]
        public["evidence_hash"] = _fingerprint(json.dumps(digest_source, sort_keys=True))
        if public.get("summary_hash") != public["evidence_hash"]:
            public.pop("model_summary", None)
        public["summary"] = public.get("model_summary") or self._fallback_summary(public)
        public["summary"]["source"] = "model" if public.get("model_summary") else "rules"
        public["summary_deferred"] = bool(raw.get("summary_deferred"))
        public["scan"] = self.scan_state()
        public["investigations"] = self._investigation_rows(12)
        public["watchlist"] = self._watchlist_rows()
        with self._state_lock:
            public["attention"] = copy.deepcopy(self._attention)
        try:
            public["environment"] = dict(self.env_info() or {})
        except Exception:
            public["environment"] = {}
        return public

    def _fallback_summary(self, public: dict) -> dict:
        risk = public.get("risk") or self._risk_for(public.get("alerts") or [])
        limited = [item.get("label") or item["source"]
                   for item in public.get("coverage", []) if item.get("state") != "available"]
        notable = [
            {"alert_id": item["id"], "explanation": item["title"]}
            for item in (public.get("alerts") or [])[:3]
        ]
        coverage_note = (
            "Not scanned: " + ", ".join(limited) + "."
            if limited else "All sources were scanned."
        )
        return {
            "headline": risk["headline"],
            "situation": risk["detail"],
            "confidence": "medium" if limited else "high",
            "coverage_note": coverage_note,
            "notable": notable,
            "recommended_checks": [],
        }

    def _summary_digest(self, public: dict) -> dict:
        return {
            "generated_at": public.get("generated_at"),
            "window_hours": public.get("window_hours"),
            "risk": public.get("risk"),
            "metrics": public.get("metrics"),
            "coverage": public.get("coverage"),
            "alerts": [
                {
                    "id": item.get("id"),
                    "severity": item.get("severity"),
                    "title": item.get("title"),
                    "detail": _bounded(item.get("detail"), 420),
                    "entity": item.get("entity_label"),
                }
                for item in (public.get("alerts") or [])[:15]
            ],
        }

    def _clean_summary(self, value: dict) -> dict:
        notable = []
        for item in value.get("notable") or []:
            if isinstance(item, dict):
                notable.append({
                    "alert_id": _bounded(item.get("alert_id"), 80),
                    "explanation": _bounded(item.get("explanation"), 500),
                })
        checks = [_bounded(item, 240) for item in (value.get("recommended_checks") or []) if _bounded(item, 240)]
        confidence = str(value.get("confidence") or "medium").lower()
        if confidence not in {"low", "medium", "high"}:
            confidence = "medium"
        return {
            "headline": _bounded(value.get("headline"), 160),
            "situation": _bounded(value.get("situation"), 1200),
            "confidence": confidence,
            "coverage_note": _bounded(value.get("coverage_note"), 500),
            "notable": notable[:5],
            "recommended_checks": checks[:5],
        }

    def get_overview(self) -> dict:
        scan = self.scan_state()            # first: "idle" must not come with the scan before
        raw = self._latest_raw()
        if raw:
            return {**self._public_snapshot(raw), "scan": scan}
        try:
            environment = dict(self.env_info() or {})
        except Exception:
            environment = {}
        with self._state_lock:
            attention = copy.deepcopy(self._attention)
        return {
            "generated_at": None,
            "window_hours": 24,
            "coverage": [],
            "timeline": [],
            "alerts": [],
            "known": [],
            "whitelisted_activity": [],
            "whitelist": self._whitelist_rows(),
            "alert_filters": self._alert_filters(),
            "investigations": self._investigation_rows(12),
            "watchlist": self._watchlist_rows(),
            "attention": attention,
            "environment": environment,
            "metrics": {"open_alerts": 0, "hidden_alerts": 0, "coverage_available": 0, "coverage_total": 0},
            "risk": {"state": "quiet", "headline": "No scan yet", "detail": "Run a scan to check this PC."},
            "summary": {
                "headline": "No scan yet",
                "situation": "Run a scan to check this PC.",
                "confidence": "low",
                "coverage_note": "",
                "notable": [],
                "recommended_checks": [],
                "source": "rules",
            },
            "scan": scan,
        }

    def summarize_now(self) -> dict:
        raw = self._latest_raw()
        if not raw:
            return {"ok": False, "error": "Run a security scan first."}
        if not self.summarizer:
            return {"ok": False, "error": "Summaries are not available."}
        if self.model_busy():
            return {"ok": False, "busy": True, "error": "The model is busy. Try again when the current chat finishes."}
        if not self.model_ready():
            return {"ok": False, "error": "No model is loaded. Load a model and try again."}
        public = self._public_snapshot(raw)
        summary = self.summarizer("overview", self._summary_digest(public))
        if not isinstance(summary, dict):
            return {"ok": False, "error": "Couldn't generate a summary. Try again."}
        raw["model_summary"] = self._clean_summary(summary)
        raw["summary_hash"] = public["evidence_hash"]
        raw["summary_deferred"] = False
        with self._db() as db:
            db.execute(
                "INSERT INTO scans(created_at, payload_json) VALUES (?, ?)",
                (_now(), json.dumps(raw, ensure_ascii=False)),
            )
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self._public_snapshot(raw)}

    def add_whitelist(self, alert_id: str, reason: str = "") -> dict:
        raw = self._latest_raw()
        alert = next((item for item in (raw or {}).get("alerts_all", []) if item.get("id") == alert_id), None)
        if not alert:
            return {"ok": False, "error": "Alert not found in the latest scan."}
        if not alert.get("whitelistable"):
            return {"ok": False, "error": "System-level alerts can't be allowed."}
        entity_key = str(alert.get("entity_key") or "").strip()
        if not entity_key:
            return {"ok": False, "error": "System-level alerts can't be allowed."}
        whitelist_id = f"allow-{_fingerprint(entity_key)}"
        now = _now()
        with self._db() as db:
            existing = db.execute(
                "SELECT behaviors_json FROM whitelist WHERE entity_key = ?", (entity_key,)
            ).fetchone()
            try:
                behaviors = set(json.loads(existing["behaviors_json"] or "[]")) if existing else set()
            except Exception:
                behaviors = set()
            behaviors.add(str(alert.get("kind") or "unknown"))
            db.execute(
                "INSERT INTO whitelist(id, entity_key, label, reason, behaviors_json, created_at, last_seen) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(entity_key) DO UPDATE SET label=excluded.label, reason=excluded.reason, "
                "behaviors_json=excluded.behaviors_json, last_seen=excluded.last_seen",
                (
                    whitelist_id,
                    entity_key,
                    _bounded(alert.get("entity_label") or alert.get("title"), 180),
                    _bounded(reason, 300),
                    json.dumps(sorted(behaviors)),
                    now,
                    now,
                ),
            )
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "whitelist_id": whitelist_id, "overview": self.get_overview()}

    def remove_whitelist(self, whitelist_id: str) -> dict:
        with self._db() as db:
            cursor = db.execute("DELETE FROM whitelist WHERE id = ?", (str(whitelist_id),))
        if not cursor.rowcount:
            return {"ok": False, "error": "Whitelist entry not found."}
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    def stop_server(self, finding_id: str) -> dict:
        """Stop a server a model started. The stopper checks again, on the live PC, that
        it is the same program and that a model started it."""
        raw = self._latest_raw()
        rows = [*(raw or {}).get("alerts_all", []), *(raw or {}).get("known", [])]
        row = next((item for item in rows if item.get("id") == finding_id and item.get("server")), None)
        if not row or not self.server_stopper:
            return {"ok": False, "error": "This server is not in the latest scan. Run a new scan."}
        result = self.server_stopper(int(row["server"].get("port") or 0), int(row["server"].get("pid") or 0))
        if not result.get("ok"):
            return {"ok": False, "error": result.get("error") or "Couldn't stop the server."}
        for key in ("alerts_all", "known"):
            raw[key] = [item for item in raw.get(key, []) if item.get("id") != finding_id]
        with self._db() as db:
            db.execute("INSERT INTO scans(created_at, payload_json) VALUES (?, ?)",
                       (_now(), json.dumps(raw, ensure_ascii=False)))
            # started again after this, it is news again
            db.execute("DELETE FROM notifications WHERE alert_id = ?", (finding_id,))
        with self._state_lock:
            self._attention["alerts"] = [a for a in self._attention.get("alerts") or [] if a.get("id") != finding_id]
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "overview": self.get_overview()}

    # ---- asking a model about one of them -----------------------------------------------
    @staticmethod
    def _items(raw: dict) -> list[dict]:
        """Everything a scan shows, in the page's own order and in one shape."""
        day = [{**row, "title": row.get("label"), "first_seen": row.get("time"), "kind": "event",
                "severity": "info", "entity_label": ""} for row in raw.get("timeline") or []]
        return [*(raw.get("alerts_all") or []), *day, *(raw.get("known") or [])]

    def find_item(self, wanted: str) -> tuple[dict | None, list[dict]]:
        """(the finding, []) for an id or for words that fit one; (None, the ones they
        could mean) otherwise. An id is also looked up in earlier scans, so a chat can
        still ask about something that has left the page since."""
        wanted = _bounded(wanted, 300)
        latest = self._items(self._latest_raw() or {})
        if re.fullmatch(r"(?:sec|day)-[0-9a-f]{16}", wanted):
            hit = next((row for row in latest if row.get("id") == wanted), None)
            if hit:
                return hit, []
            with self._db() as db:
                scans = db.execute("SELECT payload_json FROM scans ORDER BY id DESC LIMIT 120").fetchall()
            for scan in scans:
                try:
                    hit = next((row for row in self._items(json.loads(scan["payload_json"]))
                                if row.get("id") == wanted), None)
                except (ValueError, TypeError, AttributeError):
                    continue
                if hit:
                    return hit, []
            return None, []
        low = wanted.lower()
        if not low:
            return None, []
        fits = [row for row in latest if low in str(row.get("title") or "").lower()
                or low in str(row.get("entity_label") or "").lower()]
        if not fits:
            words = {w for w in re.findall(r"[\w.:/-]{4,}", low)}
            fits = [row for row in latest if words & set(re.findall(r"[\w.:/-]{4,}", str(row.get("title") or "").lower()))]
        return (fits[0], []) if len(fits) == 1 else (None, fits[:12])

    @staticmethod
    def item_facts(row: dict) -> dict:
        """One finding as the model gets it: what the page says, and the raw records behind it."""
        evidence = []
        for item in (row.get("evidence") or [])[:4]:
            evidence.append({_bounded(key, 64): _bounded(value, 700) for key, value in list(item.items())[:10]
                             if value not in (None, "", [])} if isinstance(item, dict) else _bounded(item, 500))
        facts = {
            "id": _bounded(row.get("id"), 120),
            "title": _bounded(row.get("title"), 220),
            "when": _bounded(row.get("first_seen"), 40),
            "times_seen": int(row.get("count") or 1),
            "source": _bounded(row.get("source"), 80),
            "kind": _bounded(row.get("kind"), 100),
            "severity": _bounded(row.get("severity"), 20),
            "detail": _bounded(row.get("detail"), 700),
            "why_it_counts_as_fine": _bounded(row.get("reason"), 240) if row.get("severity") == "known" else "",
            "about": _bounded(row.get("entity_label"), 240),
            "started_in_chat": _bounded(row.get("chat_title"), 160),
            "records": evidence,
        }
        return {key: value for key, value in facts.items() if value not in ("", [], None)}

    def listing(self) -> dict:
        """The page in short, for a model that is asked about it."""
        raw = self._latest_raw()
        if not raw:
            return {"checked": None}
        public = self._public_snapshot(raw)

        def short(rows: list[dict], title: str = "title") -> list[dict]:
            return [{key: value for key, value in {
                "id": row.get("id"), "title": row.get(title), "detail": _bounded(row.get("detail") or row.get("reason"), 200),
                "severity": row.get("severity") if row.get("severity") != "known" else "",
                "when": row.get("first_seen") or row.get("time"), "count": row.get("count"),
            }.items() if value} for row in rows[:40]]

        return {
            "checked": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(raw.get("generated_at") or 0))),
            "summary": public["risk"]["headline"],
            "to_check": short(public["alerts"]),
            "recent_events": short(public.get("timeline") or [], "label"),
            "known_and_fine": short(public["known"]),
            "could_not_be_read": [_bounded(row.get("label"), 80) for row in public.get("coverage") or []
                                  if row.get("state") != "available"],
        }

    def investigation_context(self, alert_id: str) -> dict:
        """What a new chat about one finding starts with, and the first message in it."""
        row, _ = self.find_item(alert_id)
        if not row:
            return {"ok": False, "error": "This item is no longer available. Run a new scan."}
        raw = self._latest_raw() or {}
        context = {
            **self.item_facts(row),
            "could_not_be_read": [
                {"source": _bounded(item.get("label") or item.get("source"), 80), "note": _bounded(item.get("note"), 240)}
                for item in raw.get("coverage") or [] if item.get("state") != "available"][:4],
            "scan_created_at": raw.get("generated_at"),
        }
        return {"ok": True, "context": context, "question": f"Investigate: {context.get('title') or 'this entry'}"}

    def investigate(self, alert_id: str) -> dict:
        raw = self._latest_raw()
        alert = next((item for item in (raw or {}).get("alerts_all", []) if item.get("id") == alert_id), None)
        if not alert:
            return {"ok": False, "error": "Alert not found in the latest scan."}
        coverage = list((raw or {}).get("coverage") or [])
        unavailable = [item.get("source") for item in coverage if item.get("state") != "available"]
        report = {
            "id": f"case-{uuid.uuid4().hex[:10]}",
            "created_at": _now(),
            "alert_id": alert_id,
            "status": "complete",
            "assessment": {
                "verdict": "unresolved" if _SEVERITY_RANK.get(alert.get("severity"), 0) >= 2 else "worth_reviewing",
                "confidence": "low" if unavailable else "medium",
                "summary": alert.get("detail") or alert.get("title"),
            },
            "alert": copy.deepcopy(alert),
            "verified": [
                f"The alert came from the {alert.get('source', 'local')} collector.",
                f"Deterministic severity is {alert.get('severity', 'info')}.",
                f"{len(alert.get('evidence') or [])} bounded evidence record(s) support this alert.",
            ],
            "unknown": ([f"Unavailable source: {name}" for name in unavailable] or ["No additional source gaps were reported."]),
            "evidence": copy.deepcopy(alert.get("evidence") or []),
            "coverage": coverage,
            "model_assessment": None,
        }
        if self.summarizer and not self.model_busy():
            model_value = self.summarizer("investigation", {
                "alert": {
                    "id": alert.get("id"),
                    "severity": alert.get("severity"),
                    "title": alert.get("title"),
                    "detail": alert.get("detail"),
                    "entity": alert.get("entity_label"),
                    "evidence": alert.get("evidence"),
                },
                "coverage": coverage,
            })
            if isinstance(model_value, dict):
                report["model_assessment"] = {
                    "verdict": _bounded(model_value.get("verdict"), 60),
                    "confidence": _bounded(model_value.get("confidence"), 20),
                    "summary": _bounded(model_value.get("summary") or model_value.get("situation"), 1200),
                    "what_is_known": [_bounded(item, 300) for item in (model_value.get("what_is_known") or [])][:6],
                    "what_is_unknown": [_bounded(item, 300) for item in (model_value.get("what_is_unknown") or [])][:6],
                    "next_step": _bounded(model_value.get("next_step"), 400),
                }
        elif self.model_busy():
            report["model_deferred"] = True
        with self._db() as db:
            db.execute(
                "INSERT INTO investigations(id, created_at, alert_id, status, payload_json) VALUES (?, ?, ?, ?, ?)",
                (report["id"], report["created_at"], alert_id, report["status"], json.dumps(report, ensure_ascii=False)),
            )
        self.emit({"type": "security:update", "status": "ready"})
        return {"ok": True, "investigation": report}

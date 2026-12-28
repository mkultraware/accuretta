# SPDX-License-Identifier: AGPL-3.0-only
"""The security_overview tool: a model reads the Security overview, and looks closer at
one thing in it. A closer look answers what a person would ask first: who made this
program, is it signed, does it run now, how often has the same happened before, what
else happened at that moment, and what exactly Windows Defender objected to.

Reading only. The one thing a model chooses is which finding or program; the script is
fixed, and what goes into it travels as data.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from accuretta.core.tool_stream import _mask_github_tokens
from accuretta.core.tool_stream import _read_cmd_history
from accuretta.security.overview_rules import program_path
from accuretta.tools.powershell import _run_powershell
from accuretta.tools.security_facts import _security_collect_servers
from accuretta.tools.security_facts import _chat_facts
from accuretta.tools.security_watch import _security_overview


_MAX_PROGRAMS = 8
_SCAN_WAIT = 75.0            # a scan takes a few seconds, on a busy PC up to a minute


# $ask is the only thing that changes. It is JSON with every quote and every non-ASCII
# letter escaped, so no file name can end the string it sits in.
_CASE_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
$ask = ConvertFrom-Json '__ASK__'
$form = 'yyyy-MM-dd HH:mm:ss'
$out = [ordered]@{ programs = @(); before = @(); around = @(); defender = @(); protection = $null }
$procs = @(Get-CimInstance Win32_Process)
$svcs = @(Get-CimInstance Win32_Service)
$byId = @{}; foreach ($p in $procs) { $byId[[string]$p.ProcessId] = $p }
function Get-Values($e) {
    $d = @{}
    foreach ($n in ([xml]$e.ToXml()).Event.EventData.Data) { if ($n.Name) { $d[[string]$n.Name] = [string]$n.'#text' } }
    $d
}

$paths = @($ask.paths)
foreach ($name in $ask.names) {
    $found = @($procs | Where-Object { $_.Name -eq $name -and $_.ExecutablePath } | ForEach-Object { $_.ExecutablePath })
    if (-not $found.Count) {      # Windows hides the path of a program that runs with more rights; its service has it
        $found = @($svcs | Where-Object { $_.PathName -match ('(?i)([a-z]:\\[^"]*\\' + [regex]::Escape($name) + ')') } | ForEach-Object {
            if ($_.PathName -match ('(?i)([a-z]:\\[^"]*\\' + [regex]::Escape($name) + ')')) { $Matches[1] } })
    }
    if (-not $found.Count) {
        $found = @((Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$name").'(default)')
    }
    $paths += @($found | Where-Object { $_ } | ForEach-Object { ([string]$_).Trim('"') } | Sort-Object -Unique | Select-Object -First 2)
}
$paths = @($paths | Where-Object { $_ } | Sort-Object -Unique | Select-Object -First __MAX__)
foreach ($path in $paths) {
    $leaf = Split-Path -Leaf $path
    $file = Get-Item -LiteralPath $path -Force
    $row = [ordered]@{ path = $path; exists = [bool]$file }
    if ($file) {
        $row.size = $file.Length
        $row.created = $file.CreationTime.ToString($form)
        $row.changed = $file.LastWriteTime.ToString($form)
        $v = $file.VersionInfo
        $row.product = [string]$v.ProductName; $row.company = [string]$v.CompanyName
        $row.description = [string]$v.FileDescription; $row.version = [string]$v.ProductVersion
        if ($file.Length -lt 500MB) {
            $sig = Get-AuthenticodeSignature -LiteralPath $path
            $row.signature = [string]$sig.Status
            if ($sig.SignerCertificate) { $row.signer = $sig.SignerCertificate.GetNameInfo('SimpleName', $false) }
            if ($paths.Count -le 3) { $row.sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
        }
        $zone = Get-Content -LiteralPath $path -Stream Zone.Identifier
        if ($zone) { $row.downloaded_from = [string](@($zone | Where-Object { $_ -match '^(HostUrl|ReferrerUrl)=' }) -join ' ') }
    }
    if ($path -match '\\WindowsApps\\([^\\_]+)_') {
        $pack = Get-AppxPackage -Name $Matches[1] | Select-Object -First 1
        if ($pack) { $row.app_package = "$($pack.Name) $($pack.Version), signed for: $($pack.SignatureKind), publisher: $($pack.Publisher)" }
    }
    $own = @($svcs | Where-Object { $_.PathName -and $_.PathName.ToLower().Contains($path.ToLower()) })
    $row.services = @($own | Select-Object -First 3 | ForEach-Object {
        "$($_.DisplayName) ($($_.Name)): $($_.State), start: $($_.StartMode), runs as $($_.StartName)" })
    $served = @($own | Where-Object { $_.ProcessId } | ForEach-Object { [int]$_.ProcessId })
    $mine = @($procs | Where-Object { $_.ExecutablePath -eq $path -or $served -contains [int]$_.ProcessId })
    $row.running = $mine.Count
    $row.processes = @($mine | Sort-Object CreationDate | Select-Object -First 3 | ForEach-Object {
        $parent = $byId[[string]$_.ParentProcessId]
        [ordered]@{ pid = $_.ProcessId; since = $_.CreationDate.ToString($form); started_by = [string]$parent.Name
            command = ([string]$_.CommandLine) } })
    if ($mine.Count) {
        $ids = @($mine | ForEach-Object { [int]$_.ProcessId })
        $net = @(Get-NetTCPConnection -State Established, Listen | Where-Object { $ids -contains $_.OwningProcess })
        $row.listens_on = @($net | Where-Object { $_.State -eq 'Listen' } | ForEach-Object { "$($_.LocalAddress):$($_.LocalPort)" } | Sort-Object -Unique | Select-Object -First 8)
        $row.connected_to = @($net | Where-Object { $_.State -eq 'Established' -and $_.RemoteAddress -notmatch '^(127\.|::1$)' } |
            ForEach-Object { "$($_.RemoteAddress):$($_.RemotePort)" } | Sort-Object -Unique | Select-Object -First 8)
    }
    $out.programs += $row
}

# the same file name in Windows' records: once is news, every week is an updater
$leaves = @(@($paths | ForEach-Object { Split-Path -Leaf $_ }) + @($ask.names) | Where-Object { $_ } | Sort-Object -Unique | Select-Object -First 3)
if ($leaves.Count) {
    $since = (Get-Date).AddDays(-45)
    $old = @(Get-WinEvent -MaxEvents 1500 -FilterHashtable @{ LogName = 'System'; Id = 7045; StartTime = $since }) +
           @(Get-WinEvent -MaxEvents 3000 -FilterHashtable @{ LogName = 'Application'; Id = 1000, 1002; StartTime = $since })
    foreach ($leaf in $leaves) {
        foreach ($set in @($old | Where-Object { (@($_.Properties | ForEach-Object { [string]$_.Value }) -join "`n").ToLower().Contains($leaf.ToLower()) } | Group-Object Id)) {
            $out.before += [ordered]@{ program = $leaf; event_id = [int]$set.Name; times = $set.Count
                newest = @($set.Group | Select-Object -First 6 | ForEach-Object { $_.TimeCreated.ToString($form) }) }
        }
    }
}

if ($ask.time) {
    $at = [datetime]::ParseExact($ask.time, $form, [Globalization.CultureInfo]::InvariantCulture)
    $span = @{ StartTime = $at.AddMinutes(-3); EndTime = $at.AddMinutes(3) }
    $near = @(Get-WinEvent -MaxEvents 40 -FilterHashtable (@{ LogName = 'System'; Id = 7045, 1074, 6005, 6006, 6008, 41, 19 } + $span)) +
            @(Get-WinEvent -MaxEvents 40 -FilterHashtable (@{ LogName = 'Application'; Id = 1000, 1002, 1033, 1034, 1040, 11707, 11724 } + $span)) +
            @(Get-WinEvent -MaxEvents 40 -FilterHashtable (@{ LogName = 'Microsoft-Windows-AppXDeploymentServer/Operational'; Id = 400, 401 } + $span))
    foreach ($e in @($near | Sort-Object TimeCreated)) {
        $out.around += [ordered]@{ time = $e.TimeCreated.ToString($form); event_id = $e.Id; from = $e.ProviderName; text = ([string]$e.Message) }
    }
}

if ($ask.threat) {
    $seen = @{}
    foreach ($e in @(Get-WinEvent -MaxEvents 300 -FilterHashtable @{
            LogName = 'Microsoft-Windows-Windows Defender/Operational'; Id = 1116, 1117, 1118, 1119; StartTime = (Get-Date).AddDays(-60) })) {
        $d = Get-Values $e
        if ($d['Threat Name'] -ne $ask.threat) { continue }
        $key = $d['Detection ID']
        if (-not $seen[$key]) { $seen[$key] = $true } else { continue }   # newest first: how it ended
        $out.defender += [ordered]@{ time = $e.TimeCreated.ToString($form); event_id = $e.Id; threat = $d['Threat Name']
            level = $d['Severity Name']; category = $d['Category Name']; found_in = $d['Path']; program = $d['Process Name']
            user = $d['Detection User']; action = $d['Action Name']; result = $d['Error Description']; ran = $d['Execution Name'] }
    }
}
if ($ask.protection) {
    $s = Get-MpComputerStatus
    if ($s) {
        $out.protection = [ordered]@{ real_time = $s.RealTimeProtectionEnabled; tamper_protection = $s.IsTamperProtected
            definitions = $s.AntivirusSignatureLastUpdated.ToString($form)
            last_quick_scan = $(if ($s.QuickScanEndTime) { $s.QuickScanEndTime.ToString($form) } else { 'never' })
            last_full_scan = $(if ($s.FullScanEndTime) { $s.FullScanEndTime.ToString($form) } else { 'never' }) }
    }
}
$json = $out | ConvertTo-Json -Compress -Depth 6
[regex]::Replace($json, '[^\x00-\x7F]', { param($m) '\u{0:x4}' -f [int][char]$m.Value })
"""


_SIGNATURES = {
    "Valid": "valid", "NotSigned": "not signed", "HashMismatch": "BROKEN: the file was changed after it was signed",
    "NotTrusted": "signed, but this PC does not trust the signer", "UnknownError": "could not be checked",
}
_EVENT_WORDS = {7045: "installed as a service", 1000: "crashed", 1002: "stopped responding"}
_EXE_NAME = re.compile(r"(?i)(?<![\w.-])([\w][\w .+-]{0,80}?\.(?:exe|dll|sys|msi|bat|cmd|ps1|vbs|scr))(?![\w])")
_STAMP = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


def _list(value) -> list:
    """PowerShell writes a list of one as the thing itself."""
    return value if isinstance(value, list) else [] if value in (None, "") else [value]


def _one_line(value, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return _mask_github_tokens(text[:limit] + ("..." if len(text) > limit else ""))


def _ask_for(row: dict) -> dict:
    """What to look up for a finding: which files, which names, when, which threat."""
    paths: list[str] = []
    names: list[str] = []
    records = [r for r in row.get("evidence") or [] if isinstance(r, dict)]
    malware = row.get("source") == "protection" and any(r.get("name") and "handled" in r for r in records)
    for text in [row.get("entity_label"), *(r.get(k) for r in records for k in ("path", "value", "consumer_payload", "details"))]:
        text = os.path.expandvars(str(text or ""))
        found = "" if malware and "CmdLine:" in text else program_path(text)
        if found:
            paths.append(found)
    if row.get("kind") == "other_servers":
        names = [n if n.lower().endswith(".exe") else n + ".exe"
                 for n in (str(r.get("name") or "").strip() for r in records if not r.get("path")) if n][:_MAX_PROGRAMS]
    elif not paths and not malware and not any(r.get("command") for r in records):
        names = [m.strip() for m in _EXE_NAME.findall(str(row.get("title") or ""))][:2]
    stamp = str(row.get("first_seen") or "")
    return {
        "paths": list({p.lower(): p for p in paths}.values())[:_MAX_PROGRAMS],
        "names": names,
        "time": stamp if _STAMP.fullmatch(stamp) else "",
        "threat": next((str(r["name"]) for r in records if r.get("name")), "") if malware else "",
        "protection": row.get("source") == "protection",
    }


def _read_case(ask: dict) -> dict:
    """The script's answer; {} when Windows gave none."""
    text = json.dumps(ask, ensure_ascii=True).replace("'", "\\u0027")
    res = _run_powershell(_CASE_PS.replace("__MAX__", str(_MAX_PROGRAMS)).replace("__ASK__", text),
                          timeout=60, max_stdout=400_000)
    try:
        value = json.loads((res.get("stdout") or "").lstrip("\ufeff").strip(), strict=False)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _tidy_program(row: dict) -> dict:
    out = {key: value for key, value in row.items() if value not in (None, "", [], {})}
    if "signature" in out:
        out["signature"] = _SIGNATURES.get(str(out["signature"]), str(out["signature"]))
    for key in ("services", "listens_on", "connected_to"):
        if key in out:
            out[key] = [_one_line(v, 200) for v in _list(out[key])]
    if "processes" in out:
        out["processes"] = [{k: _one_line(v, 400) if isinstance(v, str) else v for k, v in p.items() if v not in (None, "")}
                            for p in _list(out["processes"]) if isinstance(p, dict)]
    if not out.get("exists"):
        out["note"] = "The file is not there any more, or Windows does not let Accuretta see it."
    return out


def _tidy_defender(row: dict) -> dict:
    out = {key: _one_line(value, 700) for key, value in row.items() if value not in (None, "")}
    out.pop("event_id", None)
    where = str(row.get("found_in") or "")
    if "CmdLine:" in where:
        out["what_it_was"] = ("The text of a command that was being started, not a file on the disk. "
                              "Defender stops these by their wording, also when the command is a test or an example.")
    else:
        file = re.search(r"(?i)file:_([a-z]:\\[^;\r\n]+)", where)
        if file:
            out["what_it_was"] = "A file. " + ("It is STILL THERE." if os.path.exists(file.group(1)) else "It is gone from the disk now.")
    if row.get("event_id") == 1116:
        out["ended"] = "Found, but no record that it was dealt with."
    return out


def _models_ran_near(stamp: str, minutes: int = 10) -> list[dict]:
    """Commands models ran in Accuretta around a moment: the first suspect on this PC."""
    try:
        at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return []
    chats: dict[str, dict] = {}
    out = []
    for entry in _read_cmd_history(limit=4000):
        ts, chat_id = int(entry.get("ts") or 0) / 1000, str(entry.get("chat_id") or "")
        if chat_id and abs(ts - at) <= minutes * 60 and str(entry.get("target") or "") != "sandbox":
            out.append({"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)),
                        "chat": _chat_facts(chat_id, chats)["title"], "command": _one_line(entry.get("command"), 240)})
    return out[-8:]


def _server_now(port: int) -> dict:
    """Is something still answering on the port, and who can reach it?"""
    try:
        rows = (_security_collect_servers() or {}).get("servers") or []
    except Exception:
        return {}
    hit = next((r for r in rows if int(r.get("port") or 0) == port), None)
    if not hit:
        return {"port": port, "still_running": False}
    return {"port": port, "still_running": True,
            **{k: _one_line(hit.get(k), 300) for k in ("name", "path", "folder", "reach", "command", "started") if hit.get(k)}}


def look_closer(row: dict) -> dict:
    """What can be found out about one finding without changing anything."""
    out: dict = {}
    records = [r for r in row.get("evidence") or [] if isinstance(r, dict)]
    ask = _ask_for(row)
    raw = _read_case(ask) if os.name == "nt" else {}
    if os.name == "nt" and not raw:
        out["note"] = "Windows did not answer the closer look. Say so, and use the other tools."
    programs = [_tidy_program(p) for p in _list(raw.get("programs")) if isinstance(p, dict)]
    if programs:
        out["programs"] = programs
    before = [{"program": b.get("program"), "what": _EVENT_WORDS.get(b.get("event_id"), f"event {b.get('event_id')}"),
               "times_in_45_days": b.get("times"), "newest": _list(b.get("newest"))}
              for b in _list(raw.get("before")) if isinstance(b, dict)]
    if before:
        out["seen_before"] = before
    around = [{"time": a.get("time"), "from": a.get("from"), "text": _one_line(a.get("text"), 260)}
              for a in _list(raw.get("around")) if isinstance(a, dict)]
    if around:
        out["same_moment"] = around[:14]
    defender = [_tidy_defender(d) for d in _list(raw.get("defender")) if isinstance(d, dict)]
    if defender:
        out["defender_record"] = defender[:5]
    if raw.get("protection"):
        out["protection_now"] = raw["protection"]
    port = next((int(r.get("port") or 0) for r in records if r.get("port")), 0)
    if port and len(records) == 1:
        out["server_now"] = _server_now(port)
    if ask["time"] and row.get("source") != "servers":
        out["models_ran_near_then"] = _models_ran_near(ask["time"]) or "nothing in the 10 minutes before and after"
    return out


def _fresh_scan() -> bool:
    _security_overview.refresh()
    until = time.monotonic() + _SCAN_WAIT
    while time.monotonic() < until:
        if _security_overview.scan_state().get("status") != "scanning":
            return True
        time.sleep(0.25)
    return False


def tool_security_overview(args: dict) -> dict:
    """Read the Security overview, or look closer at one thing in it."""
    wanted = re.sub(r"\s+", " ", str(args.get("item") or "")).strip()[:300]
    listing = _security_overview.listing()
    if args.get("scan_now") is True or not listing.get("checked"):
        done = _fresh_scan()
        listing = _security_overview.listing()
        if not done:
            listing["note"] = "The new scan is still running, so this is the one before it."
    if not wanted:
        return listing
    row, could_be = _security_overview.find_item(wanted)
    if row:
        return {"finding": _security_overview.item_facts(row), "closer_look": look_closer(row)}
    if could_be:
        return {"error": "Several things fit. Call again with the id of one.",
                "items": [{"id": r.get("id"), "title": r.get("title"), "when": r.get("first_seen")} for r in could_be]}
    # not on the page, but a program on this PC: that can be looked at just the same
    if program_path(wanted) or _EXE_NAME.fullmatch(wanted):
        closer = look_closer({"title": wanted, "entity_label": wanted, "evidence": []})
        if closer.get("programs"):
            return {"note": "This is not in the Security overview.", "closer_look": closer}
    return {"error": "Nothing in the overview fits that.", **listing}

# SPDX-License-Identifier: AGPL-3.0-only
"""Evidence provenance and factual guidance for the agent loop."""

import hashlib
import json
from pathlib import Path
import re
import threading
import time
import uuid
from urllib.parse import parse_qs, urlsplit


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def identity_fingerprint(headers):
    return digest({str(key).lower(): value for key, value in headers.items()
                   if str(key).lower() in {"authorization", "cookie"}})


def feedback(name, result):
    if not isinstance(result, dict):
        return result
    failed = (result.get("error") or result.get("ok") is False or result.get("not_executed")
              or result.get("exit_code") not in (None, 0))
    if not failed:
        return result
    result = dict(result)
    message = str(result.get("error") or result.get("reason") or "").lower()
    if name == "check_syntax" and result.get("check_status") == "unchecked":
        kind, step = "check_unavailable", "Report this file as not checked. Use a supported checker if available; do not claim a syntax failure or success."
    elif result.get("scope_blocked") or result.get("wrong_execution_target"):
        kind, step = "scope_blocked", "Check the selected target and authorized scope. Do not retry through another tool."
    elif "denied" in message or result.get("reason") == "denied":
        kind, step = "permission_denied", "The action was denied. Continue with permitted work or report the blocked step."
    elif result.get("stale") or "stale" in message or "read_file on it" in message:
        kind, step = "stale_content", "Read the current file, then prepare a targeted edit against those contents."
    elif result.get("missing_arguments") or result.get("invalid_arguments"):
        kind, step = "invalid_arguments", "Correct the listed arguments using the tool schema before retrying."
    elif result.get("loop_breaker"):
        kind, step = "repeat_blocked", "Review the recorded results and choose a different check. This limit does not establish success."
    elif any(word in message for word in ("not installed", "not found on path", "no module named", "missing dependency")):
        kind, step = "missing_dependency", "Use capability_report to check available tools and runtimes before choosing an alternative."
    elif name in {"run_tests", "check_syntax"} and not result.get("not_executed"):
        kind, step = "check_failed", "Inspect the failing output, distinguish an existing failure from a regression, and rerun the relevant check after a fix."
    elif result.get("status") in (401, 403):
        kind, step = "access_response", "Access was denied by the server. Check the intended identity; this response alone proves neither a vulnerability nor its absence."
    elif result.get("status"):
        kind, step = "http_response", "Compare the recorded response with a baseline and control. An HTTP status alone does not validate a finding."
    elif "timeout" in message or "timed out" in message:
        kind, step = "timeout", "Check whether the action is still running and inspect available output before retrying."
    else:
        kind, step = "action_failed", "Inspect the original error and current state. Partial effects may remain; do not assume success or rollback."
    result["failure_guidance"] = {"category": kind, "next_step": step}
    return result


def verification_advice(path="", kind="change", sees_pictures=True):
    if kind == "bug":
        return "Choose a check that reproduces the reported problem before editing; rerun that same check after the fix. Record pre-existing failures separately."
    if kind == "startup":
        return "Inspect the resulting startup registration and executable path. Process launch and actual sign-in behavior are separate checks; report which was observed."
    if kind == "ui" or Path(path).suffix.lower() in {".html", ".css", ".jsx", ".tsx", ".vue", ".svelte"}:
        if not sees_pictures:
            return "Open the page and read its text and console errors, then exercise the affected UI interaction. You can't see pictures, so take no screenshots to check; parsing alone does not verify interaction."
        return "Exercise the affected UI interaction at the relevant size. For a text or color-only change, a focused visual check is enough; parsing alone does not verify interaction."
    return "Choose the smallest check that demonstrates the requested behavior. Use syntax checks for parsing, relevant tests for behavior, and report anything not exercised."


def response_state(result):
    if result.get("scope_blocked") or result.get("not_executed") or result.get("executed") is False:
        return "blocked"
    if (result.get("error") or result.get("potentially_truncated") or result.get("fetch_errors")
            or result.get("scan_warnings") or result.get("exit_code") not in (None, 0)):
        return "inconclusive"
    headers = {str(k).lower(): str(v) for k, v in (result.get("headers") or {}).items()}
    destination = headers.get("location", "") or str(result.get("final_url") or "")
    if result.get("status") in (401, 403) or re.search(r"/(login|signin|sign-in)(?:[/?#]|$)", destination, re.I):
        return "authentication_unavailable"
    if result.get("status") == 429 or isinstance(result.get("status"), int) and result["status"] >= 500:
        return "inconclusive"
    if result.get("ok") is False and not result.get("status"):
        return "inconclusive"
    return "observed"


def request_context(tool, args, result):
    parameters = {"query": sorted(parse_qs(urlsplit(str(args.get("url") or "")).query))}
    data = args.get("data") or args.get("body")
    if isinstance(data, dict):
        parameters["body"] = sorted(str(key) for key in data)
    elif isinstance(data, str):
        try:
            decoded = json.loads(data)
        except ValueError:
            decoded = parse_qs(data)
        if isinstance(decoded, dict):
            parameters["body"] = sorted(decoded)
    parameters["header"] = sorted(str(key).lower() for key in (args.get("headers") or {}))
    method = str(result.get("method") or args.get("method") or
                 ("POST" if tool == "http_request" and data else "GET")).upper()
    if tool == "sandbox_sqlmap":
        method = "SCANNER"
    elif tool == "rt_browser":
        method = "BROWSER"
        parameters["interaction"] = [str(args.get("action") or "snapshot").lower()]
    elif tool == "tcp_send":
        method = "TCP"
    return {"method": method, "parameters": parameters}


def tcp_address(record):
    """host:port of a raw network receipt; "" for every other receipt."""
    result = record.get("result")
    if record.get("tool") != "tcp_send" or not isinstance(result, dict) or not (result.get("host") and result.get("port")):
        return ""
    return f"{result['host']}:{result['port']}".lower()


def request_method(record):
    """Receipts of tcp_send from before 2026-12-30 say GET."""
    return "TCP" if record.get("tool") == "tcp_send" else (record.get("request_context") or {}).get("method")


def record_endpoint(record):
    """(scheme, host, path) a receipt was captured from."""
    address = tcp_address(record)
    if address:
        return "tcp", address, "/"
    parts = urlsplit(record["target"])
    return parts.scheme, parts.netloc, parts.path or "/"


def names_endpoint(target, record):
    """True when a finding's target is the endpoint a receipt was captured from. A
    network service is written host:port, tcp://host:port or only host."""
    address = tcp_address(record)
    if address:
        named = re.sub(r"^\w+://", "", str(target or "").strip().lower()).rstrip("/")
        return named in (address, address.rpartition(":")[0])
    parts = urlsplit(str(target or ""))
    return (parts.scheme, parts.netloc, parts.path or "/") == record_endpoint(record)


_HARMLESS_HEADERS = {"accept", "accept-encoding", "accept-language", "range", "user-agent"}


def open_get(record):
    """A plain GET without sign-in, key or cookie: anyone gets the same answer."""
    headers = ((record.get("request_context") or {}).get("parameters") or {}).get("header") or []
    return (request_method(record) == "GET" and record.get("identity") == "anonymous"
            and set(headers) <= _HARMLESS_HEADERS and "@" not in record_endpoint(record)[1])


def missing_address_control(records, control, location):
    """True when the control is an address that does not exist on the same host.

    An exposed file has no harmless request to its own address: every GET returns the
    secret. A 404 or 410 next to it shows that the server doesn't return the text
    everywhere. Only for plain GETs without a tested input."""
    return (location == "none" and control["result"].get("status") in (404, 410)
            and all(open_get(r) for r in [*records, control])
            and len({record_endpoint(r)[:2] for r in [*records, control]}) == 1)


def check_predicate(result, predicate):
    """Evaluate a bounded assertion against a recorded response, never against prose."""
    path = predicate.get("path")
    if not isinstance(path, list) or not 1 <= len(path) <= 8:
        raise ValueError("Assertion path must select a recorded result field.")
    value = result
    for key in path:
        if isinstance(value, dict) and isinstance(key, str) and key in value:
            value = value[key]
        elif isinstance(value, list) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            raise ValueError("Assertion field is missing from a recorded response.")
    expected = predicate.get("value")
    operation = predicate.get("operation")
    if operation == "contains":
        if not isinstance(expected, str) or not 4 <= len(expected.strip()) <= 2000 or not isinstance(value, (str, list)):
            raise ValueError("Contains assertions need 4-2000 characters and string or list evidence.")
        return expected in value
    if operation == "equals":
        if isinstance(expected, (dict, list)) or isinstance(value, (dict, list)):
            raise ValueError("Equals assertions compare scalar recorded values only.")
        return value == expected
    if operation in {"greater_than", "less_than"}:
        if isinstance(value, bool) or isinstance(expected, bool) or not isinstance(value, (int, float)) or not isinstance(expected, (int, float)):
            raise ValueError("Numeric assertions require recorded and expected numbers.")
        return value > expected if operation == "greater_than" else value < expected
    raise ValueError("Use contains, equals, greater_than, or less_than for the response assertion.")


def review_test_contract(records, control, challenge):
    issues = []
    contract = challenge.get("test")
    if not isinstance(contract, dict) or not isinstance(contract.get("assertion"), dict):
        return ["Supply a test contract with method, parameter location/name, and a response assertion."]
    method = contract.get("method")
    location, parameter = contract.get("location"), contract.get("parameter")
    if not isinstance(method, str) or method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "BROWSER", "TCP"}:
        issues.append("Specify the actual HTTP method; scanner summaries are candidate evidence only.")
    if not isinstance(location, str) or location not in {"query", "body", "header", "interaction", "none"} or not isinstance(parameter, str):
        return issues + ["Specify query, body, header, interaction, or none and the exact tested input."]
    if (location != "none" and not parameter) or (location == "none" and parameter):
        issues.append("Parameter must be nonempty unless location is none.")
    for record in records:
        context = record.get("request_context") or {}
        if request_method(record) != method:
            issues.append("The test and reproduction must record the stated method.")
        if location != "none" and parameter not in context.get("parameters", {}).get(location, []):
            issues.append("The test and reproduction must record the tested parameter or interaction in the stated location.")
        if record.get("tool") == "sandbox_sqlmap":
            issues.append("Scanner output cannot substitute for a captured reproduction response.")
        try:
            if not check_predicate(record["result"], contract["assertion"]):
                issues.append("The response assertion must pass on both supporting observations.")
        except (ValueError, TypeError) as exc:
            issues.append(str(exc))
    if len({r.get("identity_fingerprint") for r in records}) != 1:
        issues.append("Reproduction must use the same recorded identity as the original test.")
    if control:
        if control["call_id"] in {r["call_id"] for r in records}:
            issues.append("The control must come from a separate tool call.")
        strategy = contract.get("control_strategy") or "same_endpoint"
        if strategy == "same_endpoint" and not missing_address_control(records, control, location):
            refused = len(issues)
            if len({record_endpoint(r) for r in [*records, control]}) != 1:
                issues.append("A same-endpoint control must use the tested endpoint.")
            sent = request_method(control)
            if sent != method:
                issues.append("A same-endpoint control must use the stated method and tested input. "
                              f"The control used {sent}, the tested requests used {method}.")
            elif location != "none" and parameter not in (control.get("request_context") or {}).get("parameters", {}).get(location, []):
                issues.append("A same-endpoint control must use the stated method and tested input.")
            if len(issues) > refused and location == "none" and all(open_get(r) for r in records):
                issues.append("For a file or page that anyone can open, send GET without sign-in to an address "
                              "that does not exist on the same host. Its 404 answer is a valid control.")
        elif strategy == "equivalent":
            purpose = (challenge.get("control") or {}).get("purpose")
            if not isinstance(purpose, str) or len(purpose.strip()) < 12:
                issues.append("Explain why the alternate control is equivalent to the tested behavior.")
            if len({record_endpoint(r)[1] for r in [*records, control]}) != 1:
                issues.append("An equivalent control must remain on the same authorized origin.")
        elif strategy != "same_endpoint":
            issues.append("Control strategy must be same_endpoint or equivalent.")
        if control.get("tool") == "tcp_send" and not str(control["result"].get("response") or "").strip():
            issues.append("The control got no reply from the service, so it compares nothing. Send another "
                          "command that the service answers.")
        try:
            if check_predicate(control["result"], contract["assertion"]):
                issues.append("The response assertion must fail on the control.")
        except (ValueError, TypeError) as exc:
            issues.append(str(exc))
    else:
        issues.append("The control receipt must be loaded and checked.")
    return list(dict.fromkeys(issues))


class EvidenceStore:
    """Per-engagement append-only observations; summaries never replace raw records."""

    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()

    def folder(self, chat_id, mission_id):
        return self.root / digest([chat_id, mission_id])

    def record(self, chat_id, mission_id, call_id, tool, args, result):
        receipt_id = uuid.uuid4().hex
        target = (tcp_address({"tool": tool, "result": result})
                  or str(args.get("url") or args.get("target") or args.get("path") or args.get("host") or args.get("domain") or result.get("url") or ""))
        headers = args.get("headers") or {}
        credentials = {str(k).lower(): v for k, v in headers.items()
                       if str(k).lower() in {"authorization", "cookie"}}
        if args.get("cookies") and "cookie" not in credentials:
            credentials["cookie"] = "; ".join(f"{key}={value}" for key, value in args["cookies"].items())
        record = {
            "id": receipt_id, "chat_id": chat_id, "mission_id": mission_id,
            "call_id": call_id or uuid.uuid4().hex, "tool": tool, "target": target,
            # request_identity is set by the bridge when it attached a stored test
            # account itself, so it is what was actually sent, not a model label.
            "identity": str(result.get("request_identity") or args.get("session")
                            or ("explicit credentials" if any(credentials.values()) else "anonymous")),
            "identity_fingerprint": (result.get("request_identity_fingerprint")
                                     or digest([args.get("session"), identity_fingerprint(credentials)])),
            "request_sha256": digest(args), "method": request_context(tool, args, result)["method"],
            "request_context": request_context(tool, args, result),
            "created": time.time(), "state": response_state(result),
            "result": result, "result_sha256": digest(result),
        }
        record["record_sha256"] = digest(record)
        with self.lock:
            folder = self.folder(chat_id, mission_id)
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / (receipt_id + ".json")).open("x", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, default=str)
        return self.summary(record)

    @staticmethod
    def summary(record):
        return {k: v for k, v in record.items() if k != "result"}

    def read(self, chat_id, mission_id, receipt_id):
        # Small models quote a receipt ID shortened, quoted or upper-cased. A
        # unique prefix of at least 8 hex digits still names one record; the
        # integrity checks below run on the record it resolves to.
        if isinstance(receipt_id, str):
            receipt_id = receipt_id.strip().strip("'\"`").lower()
            if re.fullmatch(r"[0-9a-f]{8,31}", receipt_id):
                found = sorted(p.stem for p in self.folder(chat_id, mission_id).glob(receipt_id + "*.json"))
                if len(found) > 1:
                    raise ValueError(f"Evidence ID {receipt_id} matches {len(found)} records; "
                                     "use the full 32-character ID")
                if found:
                    receipt_id = found[0]
        if not isinstance(receipt_id, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt_id):
            raise ValueError("Invalid evidence ID: use the 32-character id from a result's evidence_receipt")
        path = self.folder(chat_id, mission_id) / (receipt_id + ".json")
        if not path.is_file():
            raise FileNotFoundError(f"No evidence {receipt_id} in this engagement; security_coverage "
                                    "without evidence_id lists the recorded ones")
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("record_sha256") and record["record_sha256"] != digest({k: v for k, v in record.items() if k != "record_sha256"})):
            raise ValueError("Evidence metadata integrity check failed")
        if (record["chat_id"] != chat_id or record["mission_id"] != mission_id
                or record["id"] != receipt_id or digest(record["result"]) != record["result_sha256"]):
            raise ValueError("Evidence integrity check failed")
        record["state"] = response_state(record["result"])
        return record

    def coverage(self, chat_id, mission_id, limit=50, offset=0):
        folder = self.folder(chat_id, mission_id)
        paths = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
        rows = []
        for path in paths[offset:offset + limit]:
            try:
                rows.append(self.summary(self.read(chat_id, mission_id, path.stem)))
            except (OSError, ValueError, KeyError):
                rows.append({"id": path.stem, "state": "evidence_unavailable"})
        return {"observations": rows, "total": len(paths), "next_offset": offset + len(rows) if offset + len(rows) < len(paths) else None,
                "note": "Observed requests are not vulnerability coverage. Untested features remain untested; identity labels are not verified account roles."}


def compare_responses(records):
    if len(records) != 3 or len({r["id"] for r in records}) != 3:
        raise ValueError("Provide three distinct evidence IDs: baseline, test, and control")
    for record in records:
        if "status" not in record["result"]:
            raise ValueError("Comparison requires recorded HTTP responses")
    base, test, control = records
    rows = []
    for role, record in zip(("baseline", "test", "control"), records):
        result = record["result"]
        body = str(result.get("body") or result.get("snippet") or "")
        headers = {str(k).lower(): str(v) for k, v in (result.get("headers") or {}).items()}
        rows.append({"role": role, **EvidenceStore.summary(record), "status": result["status"],
                     "body_sha256": digest(body), "body_characters": len(body),
                     "location": headers.get("location", ""), "final_url": result.get("final_url"),
                     "content_type": headers.get("content-type", ""),
                     "cache": {k: headers[k] for k in ("age", "vary", "x-cache", "cache-control") if k in headers}})
    changed_headers = {}
    baseline_headers = {str(k).lower(): str(v) for k, v in (base["result"].get("headers") or {}).items()}
    for role, record in (("test", test), ("control", control)):
        headers = {str(k).lower(): str(v) for k, v in (record["result"].get("headers") or {}).items()}
        changed_headers[role] = sorted(k for k in baseline_headers.keys() | headers.keys() if baseline_headers.get(k) != headers.get(k))
    return {"responses": rows, "changed_header_names": changed_headers,
            "test_matches_baseline": rows[1]["body_sha256"] == rows[0]["body_sha256"],
            "test_matches_control": rows[1]["body_sha256"] == rows[2]["body_sha256"],
            "same_identity": len({r["identity_fingerprint"] for r in records}) == 1,
            "same_origin": len({urlsplit(r["target"]).netloc for r in records}) == 1,
            "inconclusive": any(r["state"] != "observed" for r in records),
            "note": "Differences, identical bodies, and status codes do not by themselves prove or disprove a vulnerability. Raw responses remain in their evidence records."}


def review_evidence(finding, records, challenge, control_record=None):
    """Check provenance and review completeness, never infer exploitability from prose."""
    issues = review_test_contract(records, control_record, challenge)
    by_id = {r["id"]: r for r in records}
    if len(by_id) < 2:
        issues.append("A separate reproduction observation is required.")
    if len({r["call_id"] for r in records}) != len(records):
        issues.append("Reproduction must come from a separate tool call.")
    if not finding.get("target") or not finding.get("description"):
        issues.append("Provide the exact target and the claim being evaluated.")
    if any(not names_endpoint(finding.get("target"), r) for r in records):
        issues.append("Every supporting observation must match the finding endpoint.")
    if any(r["state"] != "observed" for r in records):
        issues.append("Blocked, authentication-unavailable, or inconclusive observations cannot confirm the claim.")
    for item in challenge.get("observations") or []:
        record = by_id.get(item.get("evidence_id")) if isinstance(item, dict) else None
        quote = item.get("quote", "") if isinstance(item, dict) else ""
        if not record or (quote and (not isinstance(quote, str) or quote not in encoded(record["result"]).decode("utf-8"))):
            issues.append("Optional observation notes must reference supporting evidence and quote it exactly when a quote is supplied.")
    for field in ("expected_boundary", "demonstrated_impact", "alternative_explanation", "disproof_check", "limitations"):
        if not isinstance(challenge.get(field), str) or len(challenge[field].strip()) < 12:
            issues.append(f"Explain {field.replace('_', ' ')}.")
    control = challenge.get("control")
    if not isinstance(control, dict) or not control.get("evidence_id"):
        issues.append("Supply a separate control evidence ID.")
    contract = challenge.get("test") if isinstance(challenge.get("test"), dict) else {}
    missing_address = bool(records and control_record and contract.get("control_strategy") != "equivalent"
                           and missing_address_control(records, control_record, contract.get("location")))
    return {**({"control_note": "an address that does not exist on the same host"} if missing_address else {}),
            "eligible": not issues, "issues": issues, "finding_sha256": digest(finding),
            "evidence_ids": list(by_id), "challenge": challenge,
            "note": "Eligibility confirms evidence binding and review completeness, not independent proof of the model's interpretation. Report limitations and actual demonstrated impact."}

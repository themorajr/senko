"""WSTG / CWE coverage of a run (v0.9.0i).

``data/wstg.json`` lists the OWASP Web Security Testing Guide tests (IDs, names and
links, taken from the WSTG checklist; CC BY-SA 4.0, see ``data/WSTG-NOTICE.md``). This
module places a run's work on that list: a test is ``finding`` when a reported finding
belongs to it, ``reviewed`` when the coverage ledger names it (surface, risk area or
evidence matched by keywords) and ``not_seen`` otherwise. The keyword map is Senko's
own and approximate; it tells the operator where to look, not a certification.

Findings' CWE ids are listed with links to MITRE's CWE pages.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

from senko.api.findings import weakness_class


DATA = Path(__file__).parent / "data" / "wstg.json"

# Finding weakness class (findings.weakness_class) -> WSTG tests.
CLASS_TESTS: dict[str, tuple[str, ...]] = {
    "sqli": ("WSTG-INJT-01",),
    "xss": ("WSTG-CLNT-01",),
    "ssrf": ("WSTG-INJT-23",),
    "idor": ("WSTG-ATHZ-04", "WSTG-APIT-02"),
    "csrf": ("WSTG-SESS-05",),
    "rce": ("WSTG-INJT-06", "WSTG-INJT-05"),
    "lfi": ("WSTG-ATHZ-01",),
    "xxe": ("WSTG-INJT-10",),
    "ssti": ("WSTG-INJT-07",),
    "open_redirect": ("WSTG-INJT-24", "WSTG-CLNT-04"),
    "auth_bypass": ("WSTG-ATHN-03", "WSTG-ATHZ-02"),
    "info_disclosure": ("WSTG-INFO-05", "WSTG-ERRH-01"),
}

# Words in coverage entries -> WSTG tests (lower-case substrings; Senko's own map).
KEYWORDS: dict[str, tuple[str, ...]] = {
    "WSTG-INFO-02": ("server banner", "fingerprint", "server header", "web server version"),
    "WSTG-INFO-03": ("robots.txt", "sitemap.xml", "security.txt", "metafile"),
    "WSTG-INFO-04": ("attack surface", "subdomain", "port scan", "nmap"),
    "WSTG-INFO-05": ("comment", "source map", "information leak", "info disclosure"),
    "WSTG-INFO-06": ("entry point", "parameter discovery", "endpoint discovery", "crawl"),
    "WSTG-INFO-08": ("framework", "technology", "wappalyzer", "tech stack"),
    "WSTG-CONF-03": ("backup file", ".bak", ".old", "unreferenced", ".git", ".env"),
    "WSTG-CONF-04": ("admin panel", "admin interface", "/admin", "management console"),
    "WSTG-CONF-05": ("http method", "options method", "trace method", "put method"),
    "WSTG-CONF-06": ("hsts", "strict-transport"),
    "WSTG-CONF-09": ("s3 bucket", "cloud storage", "blob storage"),
    "WSTG-CONF-10": ("content security policy", "csp"),
    "WSTG-CONF-12": ("security header", "x-frame-options", "x-content-type"),
    "WSTG-CONF-14": ("cache poisoning",),
    "WSTG-IDNT-02": ("registration", "sign up", "signup"),
    "WSTG-IDNT-04": ("user enumeration", "account enumeration", "username enumeration"),
    "WSTG-ATHN-01": ("default credential", "default password"),
    "WSTG-ATHN-02": ("lockout", "lock out", "brute force", "rate limit login"),
    "WSTG-ATHN-03": ("authentication bypass", "auth bypass", "login bypass"),
    "WSTG-ATHN-08": ("password reset", "forgot password", "password change"),
    "WSTG-ATHN-10": ("mfa", "2fa", "otp", "multi-factor"),
    "WSTG-ATHZ-01": ("path traversal", "directory traversal", "file inclusion", "lfi"),
    "WSTG-ATHZ-02": ("authorization", "access control", "forced browsing"),
    "WSTG-ATHZ-03": ("privilege escalation", "role escalation"),
    "WSTG-ATHZ-04": ("idor", "insecure direct object", "object reference", "bola"),
    "WSTG-ATHZ-05": ("oauth",),
    "WSTG-SESS-01": ("session management", "session token", "session id"),
    "WSTG-SESS-02": ("cookie attribute", "httponly", "samesite", "secure flag"),
    "WSTG-SESS-03": ("session fixation",),
    "WSTG-SESS-05": ("csrf", "cross site request forgery", "cross-site request forgery"),
    "WSTG-SESS-06": ("logout",),
    "WSTG-SESS-07": ("session timeout", "session expiry"),
    "WSTG-SESS-10": ("jwt", "json web token"),
    "WSTG-INJT-01": ("sql injection", "sqli", "sqlmap"),
    "WSTG-INJT-02": ("nosql",),
    "WSTG-INJT-03": ("ldap injection",),
    "WSTG-INJT-05": ("code injection", "eval("),
    "WSTG-INJT-06": ("command injection", "os command", "rce"),
    "WSTG-INJT-07": ("template injection", "ssti"),
    "WSTG-INJT-10": ("xml injection", "xxe", "xml external entit"),
    "WSTG-INJT-13": ("deserialization",),
    "WSTG-INJT-15": ("prototype pollution",),
    "WSTG-INJT-16": ("mass assignment",),
    "WSTG-INJT-18": ("parameter pollution",),
    "WSTG-INJT-20": ("request smuggling",),
    "WSTG-INJT-21": ("host header",),
    "WSTG-INJT-23": ("ssrf", "server-side request forgery", "server side request forgery"),
    "WSTG-INJT-24": ("open redirect", "url redirect"),
    "WSTG-ERRH-01": ("error handling", "stack trace", "verbose error", "debug page"),
    "WSTG-CRYP-01": ("tls", "ssl", "cipher", "certificate"),
    "WSTG-CRYP-03": ("unencrypted", "cleartext", "plain http"),
    "WSTG-BUSL-01": ("business logic", "data validation"),
    "WSTG-BUSL-05": ("function limit", "coupon", "replay"),
    "WSTG-BUSL-06": ("workflow", "work flow", "checkout flow"),
    "WSTG-BUSL-08": ("file upload", "upload"),
    "WSTG-BUSL-10": ("payment", "price manipulation"),
    "WSTG-CLNT-01": ("xss", "cross site scripting", "cross-site scripting"),
    "WSTG-CLNT-02": ("dom xss", "javascript execution"),
    "WSTG-CLNT-03": ("html injection",),
    "WSTG-CLNT-07": ("cors", "cross origin resource sharing"),
    "WSTG-CLNT-08": ("clickjacking", "frame"),
    "WSTG-CLNT-09": ("websocket",),
    "WSTG-CLNT-11": ("localstorage", "local storage", "browser storage"),
    "WSTG-APIT-01": ("api recon", "openapi", "swagger", "api docs"),
    "WSTG-APIT-02": ("bola", "object level authorization"),
    "WSTG-APIT-03": ("excessive data exposure",),
    "WSTG-APIT-04": ("function level authorization", "bfla"),
    "WSTG-APIT-06": ("rate limit", "resource consumption"),
    "WSTG-APIT-08": ("graphql",),
}
_CWE = re.compile(r"(\d{1,5})")


@cache
def catalog() -> dict[str, Any]:
    return dict(json.loads(DATA.read_text(encoding="utf-8")))


def _word(keyword: str) -> str:
    head = r"(?<![a-z0-9])" if keyword[:1].isalnum() else ""
    tail = r"(?![a-z0-9])" if keyword[-1:].isalnum() else ""
    return f"{head}{re.escape(keyword)}{tail}"


@cache
def _patterns() -> dict[str, re.Pattern[str]]:
    """One regex per test; a keyword matches as a whole word ("rce" not in "force")."""
    return {test: re.compile("|".join(_word(w) for w in words)) for test, words in KEYWORDS.items()}


def _hits(text: str) -> set[str]:
    lower = text.lower()
    return {test for test, pattern in _patterns().items() if pattern.search(lower)}


def run_wstg(coverage: dict[str, Any], findings: list[dict[str, Any]]) -> dict[str, Any]:
    """WSTG tests touched by a run, by category, and the CWE ids of its findings."""
    found: dict[str, list[str]] = {}
    cwes: dict[str, int] = {}
    for finding in findings:
        if finding.get("verification") == "false_positive":
            continue
        matched = set(CLASS_TESTS.get(weakness_class(finding), ()))
        matched |= _hits(str(finding.get("title") or ""))
        for test in matched:
            found.setdefault(test, []).append(str(finding.get("title") or "")[:120])
        match = _CWE.search(str(finding.get("cwe") or ""))
        if match:
            cwes[match.group(1)] = cwes.get(match.group(1), 0) + 1
    reviewed: set[str] = set()
    for entry in coverage.get("entries") or []:
        reviewed |= _hits(
            " ".join(str(entry.get(k) or "")[:400] for k in ("surface", "risk_area", "evidence"))
        )
    data = catalog()
    categories = []
    totals = {"finding": 0, "reviewed": 0, "not_seen": 0}
    for category in data["categories"]:
        rows: list[dict[str, Any]] = []
        for test in category["tests"]:
            state = (
                "finding"
                if test["id"] in found
                else "reviewed"
                if test["id"] in reviewed
                else "not_seen"
            )
            totals[state] += 1
            rows.append({**test, "state": state, "findings": found.get(test["id"], [])[:5]})
        categories.append(
            {
                "id": category["id"],
                "name": category["name"],
                "tests": rows,
                "touched": sum(1 for t in rows if t["state"] != "not_seen"),
            }
        )
    return {
        "source": {k: data.get(k) for k in ("source", "url", "commit", "license", "retrieved")},
        "totals": totals,
        "categories": categories,
        "cwe": [
            {
                "id": f"CWE-{num}",
                "count": count,
                "url": f"https://cwe.mitre.org/data/definitions/{num}.html",
            }
            for num, count in sorted(cwes.items(), key=lambda kv: (-kv[1], int(kv[0])))
        ],
    }


__all__ = ["CLASS_TESTS", "KEYWORDS", "catalog", "run_wstg"]

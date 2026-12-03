"""
The cloud License Issuer (tools/license_cloud, a Cloudflare Worker in
JavaScript) must produce licenses that the app's own verifier accepts, and
read request codes exactly as the desktop Issuer does. These tests sign with
the Worker's code (through Node) and verify with src/licensing/verify.py.

Skipped when Node 20+ is not installed.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "tools" / "license_cloud" / "test" / "cli.mjs"
sys.path.insert(0, str(ROOT))

from src.licensing import request_code  # noqa: E402
from src.licensing.model import canonical_json, parse_utc  # noqa: E402
from src.licensing.verify import Reason, verify_license_data  # noqa: E402
from tools import vendor_lib as vl  # noqa: E402


def _node_ok() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    try:
        major = int(subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip().lstrip("v").split(".")[0])
    except Exception:
        return False
    return major >= 20


pytestmark = pytest.mark.skipif(not _node_ok(), reason="Node 20+ not installed")


def js(command):
    result = subprocess.run(
        ["node", str(CLI)],
        input=json.dumps(command),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    folder = tmp_path_factory.mktemp("keys")
    private_path, _ = vl.generate_keypair(folder, bits=2048, passphrase="")
    private_key = vl.load_private_key(private_path)
    return {
        "pem": private_path.read_text(),
        "private": private_key,
        "public": private_key.public_key(),
    }


def verify(document, public_key):
    return verify_license_data(document, public_key, check_machine=False, check_clock=False)


def test_cloud_license_verifies_in_app(keys):
    fingerprint = "0123456789abcdef0123456789abcdef"
    code = request_code.encode(fingerprint)
    out = js({"op": "issue", "pem": keys["pem"], "opts": {
        "customer": "Acme Exam Centre", "request": f"Hi, my code is {code} thanks",
        "expires": "2099-03-31", "features": "core,ocr", "seats": 3, "edition": "pro", "note": "order 42",
    }})
    assert "error" not in out, out
    doc = out["document"]
    status = verify(doc, keys["public"])
    assert status.valid and status.reason == Reason.VALID
    p = doc["payload"]
    assert p["machine"] == fingerprint
    assert p["features"] == ["core", "ocr"]
    assert p["seats"] == 3 and p["edition"] == "pro" and p["note"] == "order 42"
    assert p["expires_at"] == vl.iso_utc("2099-03-31")
    assert p["format"] == 1 and doc["key_id"] == "v1"
    assert len(p["license_id"]) == 16 and int(p["license_id"], 16) >= 0
    # The .omrlic text the page downloads parses back to the same document
    assert json.loads(out["text"]) == doc
    assert out["filename"] == "acme-exam-centre.omrlic"


def test_payload_keys_and_types_match_desktop_issuer(keys):
    desktop = vl.issue_license(keys["private"], customer="X", machine="0" * 32)
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": "X", "machine": "0" * 32}})
    cloud = out["document"]
    assert list(cloud) == list(desktop)
    assert list(cloud["payload"]) == list(desktop["payload"])
    for key, value in desktop["payload"].items():
        assert type(cloud["payload"][key]) is type(value), key
    assert cloud["payload"]["features"] == ["core"]
    assert cloud["payload"]["edition"] == "standard"


def test_issued_at_parses_on_python38_rules(keys):
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": "X", "floating": True}})
    issued = out["document"]["payload"]["issued_at"]
    # Python 3.8's fromisoformat needs exactly 3 or 6 fraction digits and +HH:MM
    assert len(issued) == len("2026-12-03T11:57:21.123000+00:00"), issued
    when = parse_utc(issued)
    assert abs((datetime.now(timezone.utc) - when).total_seconds()) < 120


def test_unicode_and_escapes_sign_identically(keys):
    customer = 'Shri "Ram" Vidya Mandir, झाँसी \\ Ünïcödé 😀\ttab'
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": customer, "floating": True, "note": "line1\nline2\u0001"}})
    doc = out["document"]
    assert doc["payload"]["customer"] == customer
    assert doc["payload"]["machine"] is None
    assert verify(doc, keys["public"]).valid
    # And the reverse: the desktop issuer's license verifies in the Worker
    desktop = vl.issue_license(keys["private"], customer=customer, floating=True, note="x y")
    assert js({"op": "verify", "pem": keys["pem"], "document": desktop})["ok"] is True
    # Tampering is caught on both sides
    desktop["payload"]["seats"] = 99
    assert js({"op": "verify", "pem": keys["pem"], "document": desktop})["ok"] is False


@pytest.mark.parametrize("value", [
    {"b": 1, "a": [None, True, False], "c": {"z": "é", "y": "\u001f\u007f"}},
    {"k": "quote\" back\\ slash / \b\f\n\r\t"},
    {"emoji": "😀", "é": 1, "e": 2, "￿": 3},
])
def test_canonical_json_matches_python(value):
    assert js({"op": "canonical", "value": value})["text"].encode("utf-8") == canonical_json(value)


def test_expired_and_tampered_are_refused(keys):
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": "X", "floating": True, "expires": "2000-01-01"}})
    assert out.get("input_error") and "past" in out["error"]
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": "X", "floating": True}})
    doc = out["document"]
    doc["payload"]["customer"] = "Someone else"
    assert verify(doc, keys["public"]).reason == Reason.BAD_SIGNATURE


def test_machine_binding_checked_by_app(keys, monkeypatch):
    from src.licensing import fingerprint as fp_module

    fingerprint = "fedcba9876543210fedcba9876543210"
    out = js({"op": "issue", "pem": keys["pem"], "opts": {"customer": "X", "request": request_code.encode(fingerprint)}})
    doc = out["document"]
    monkeypatch.setattr(fp_module, "machine_fingerprint", lambda: fingerprint)
    assert verify_license_data(doc, keys["public"], check_clock=False).valid
    monkeypatch.setattr(fp_module, "machine_fingerprint", lambda: "1" * 32)
    assert verify_license_data(doc, keys["public"], check_clock=False).reason == Reason.WRONG_MACHINE


def test_request_parsing_matches_desktop():
    import secrets

    fingerprints = [secrets.token_hex(16) for _ in range(20)]
    texts = []
    for fp in fingerprints:
        code = request_code.encode(fp)
        texts += [
            code,
            code.lower().replace("-", " "),
            request_code.request_file_text(code, "LAB-PC-1", "Windows 7"),
            json.dumps({"code": code, "hostname": "x"}),
            json.dumps({"fingerprint": fp.upper()}),
            f"Dear vendor,\n\nPlease activate {fp}.\n",
            code.replace("O", "0").replace("I", "1").replace("B", "8"),
        ]
    bad = [
        "", "hello", "OMR1-AAAAA", "{not json", json.dumps({"x": 1}),
        # one character changed: checksum must catch it
        request_code.encode(fingerprints[0])[:-1] + ("A" if not request_code.encode(fingerprints[0]).endswith("A") else "B"),
    ]
    results = js([{"op": "fingerprint_from_text", "text": t} for t in texts + bad])
    for text, got in zip(texts + bad, results):
        try:
            expected = request_code.fingerprint_from_text(text)
        except request_code.RequestCodeError:
            expected = None
        if expected is None:
            assert "error" in got, (text, got)
        else:
            assert got.get("fingerprint") == expected, (text, got)


def test_key_fingerprint_matches_export_tool(keys):
    sys.path.insert(0, str(ROOT / "tools" / "license_cloud"))
    import export_key

    assert js({"op": "key_fingerprint", "pem": keys["pem"]})["fingerprint"] == export_key.spki_fingerprint(keys["public"])


def test_encrypted_key_is_refused_with_a_clear_message(tmp_path):
    private_path, _ = vl.generate_keypair(tmp_path, bits=2048, passphrase="secret")
    out = js({"op": "issue", "pem": private_path.read_text(), "opts": {"customer": "X", "floating": True}})
    assert "export_key.py" in out["error"]


def test_export_key_round_trip(tmp_path):
    """export_key.py output (piped) is what the Worker imports."""
    private_path, public_path = vl.generate_keypair(tmp_path, bits=2048, passphrase="pw")
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "license_cloud" / "export_key.py"), str(private_path), "--public", str(public_path)],
        input="pw\n", capture_output=True, text=True, start_new_session=True,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT)},
    )
    # getpass needs a terminal; without one it falls back to stdin, which is empty here
    if "BEGIN PRIVATE KEY" not in result.stdout:
        pytest.skip("getpass could not read a passphrase in this environment")
    out = js({"op": "issue", "pem": result.stdout, "opts": {"customer": "X", "floating": True}})
    public = vl.load_private_key(private_path, "pw").public_key()
    assert verify(out["document"], public).valid


@pytest.mark.parametrize("customer", ["Acme Exam Centre", "  ", "Ünï Cödé!", "a/b\\c"])
def test_filename_matches_desktop(customer):
    slug = "".join(c for c in customer.lower().replace(" ", "-") if c.isalnum() or c == "-") or "license"
    assert js({"op": "filename", "customer": customer})["filename"] == f"{slug}.omrlic"

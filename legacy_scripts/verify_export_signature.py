import argparse
import csv
import hashlib
import hmac
import json
import os
import sys
from urllib.parse import parse_qsl, urlencode


def _canonicalize_query(query: str) -> str:
    raw = str(query or "").strip()
    if not raw:
        return ""
    excluded = {"evidence_signature", "x_evidence_signature"}
    pairs = parse_qsl(raw, keep_blank_values=True)
    filtered = []
    for key, val in pairs:
        if str(key or "").strip().lower() in excluded:
            continue
        filtered.append((key, val))
    filtered.sort(key=lambda item: (str(item[0]), str(item[1])))
    return urlencode(filtered, doseq=True)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _compute_chain_sha_from_csv(path: str) -> tuple[str, int]:
    rows = []
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            rows.append(row)
    if not rows:
        return hashlib.sha256(b"").hexdigest(), 0
    chain_inputs = []
    for row in rows:
        digest = str(row.get("evidence_chain_sha256") or "").strip().lower()
        if digest:
            chain_inputs.append(digest)
    chain_sha = hashlib.sha256("\n".join(chain_inputs).encode("utf-8")).hexdigest()
    return chain_sha, len(rows)


def _build_signature(
    *,
    secret: str,
    file_sha256: str,
    chain_sha256: str,
    signed_at: str,
    row_count: int,
    query: str,
) -> str:
    signing_text = "\n".join(
        [
            str(file_sha256 or "").strip().lower(),
            str(chain_sha256 or "").strip().lower(),
            str(signed_at or "").strip(),
            str(max(0, int(row_count or 0))),
            str(query or "").strip(),
        ]
    )
    return hmac.new(
        str(secret or "").encode("utf-8"),
        signing_text.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def main():
    parser = argparse.ArgumentParser(
        description="Offline verification for /api/events/export signature and chain hash."
    )
    parser.add_argument("--csv", required=True, help="Path to exported CSV file.")
    parser.add_argument("--signed-at", required=True, help="X-Evidence-Export-Signed-At")
    parser.add_argument("--row-count", required=True, type=int, help="X-Evidence-Export-Row-Count")
    parser.add_argument("--signature", required=True, help="X-Evidence-Export-Signature")
    parser.add_argument("--chain-sha256", required=True, help="X-Evidence-Export-Chain-SHA256")
    parser.add_argument(
        "--file-sha256",
        default="",
        help="X-Evidence-Export-SHA256 (optional; if empty uses local file digest only).",
    )
    parser.add_argument("--query", default="", help="Original export query string (e.g. scope=traffic).")
    parser.add_argument(
        "--secret",
        default="",
        help="Signing secret; fallback to env EVIDENCE_EXPORT_SIGNING_SECRET or INGEST_SIGNING_SECRET.",
    )
    args = parser.parse_args()

    csv_path = str(args.csv or "").strip()
    if not csv_path or not os.path.exists(csv_path):
        print(json.dumps({"ok": False, "error": "csv_not_found", "path": csv_path}, ensure_ascii=False))
        return 2

    secret = str(args.secret or "").strip()
    if not secret:
        secret = (
            str(os.getenv("EVIDENCE_EXPORT_SIGNING_SECRET", "") or "").strip()
            or str(os.getenv("INGEST_SIGNING_SECRET", "") or "").strip()
        )
    if not secret:
        print(json.dumps({"ok": False, "error": "secret_required"}, ensure_ascii=False))
        return 2

    provided_signature = str(args.signature or "").strip().lower()
    if provided_signature.startswith("sha256="):
        provided_signature = provided_signature.split("=", 1)[1].strip().lower()

    local_file_sha = _sha256_file(csv_path)
    header_file_sha = str(args.file_sha256 or "").strip().lower()
    chain_sha_from_csv, csv_row_count = _compute_chain_sha_from_csv(csv_path)
    provided_chain_sha = str(args.chain_sha256 or "").strip().lower()
    query = _canonicalize_query(args.query or "")

    expected_signature = _build_signature(
        secret=secret,
        file_sha256=header_file_sha or local_file_sha,
        chain_sha256=provided_chain_sha,
        signed_at=str(args.signed_at or "").strip(),
        row_count=int(args.row_count),
        query=query,
    )

    checks = {
        "file_sha_match": (not header_file_sha) or (header_file_sha == local_file_sha),
        "chain_sha_match": provided_chain_sha == chain_sha_from_csv,
        "row_count_match": int(args.row_count) == int(csv_row_count),
        "signature_match": hmac.compare_digest(provided_signature, expected_signature),
    }
    ok = all(checks.values())

    print(
        json.dumps(
            {
                "ok": ok,
                "checks": checks,
                "local_file_sha256": local_file_sha,
                "header_file_sha256": header_file_sha,
                "local_chain_sha256": chain_sha_from_csv,
                "header_chain_sha256": provided_chain_sha,
                "expected_signature": expected_signature,
                "provided_signature": provided_signature,
                "canonical_query": query,
                "csv_row_count": csv_row_count,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

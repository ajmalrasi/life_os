"""Conservative cross-source matching for the private spending-history pilot.

This module only emits review candidates. It never approves financial records or
collapses observations into accepted spending.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


MATCHING_VERSION = "history-matching-v1"
INPUT_FILES = (
    "card_candidates.json",
    "bank_candidates.json",
    "wallet-paylater-candidates.json",
)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
            return None
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _tokens(text: str) -> set[str]:
    return {x.upper() for x in re.findall(r"[A-Z0-9]{4,}", text.upper())}


def _evidence_text(row: dict[str, Any]) -> str:
    evidence = row.get("evidence") or {}
    return " ".join(
        str(value or "")
        for value in (
            row.get("description"), row.get("source_destination"),
            evidence.get("pdf_row_text"), evidence.get("csv_transaction_id"),
            row.get("reference"), row.get("transaction_reference"),
        )
    )


def _observation_id(doc_key: str, index: int, row: dict[str, Any]) -> tuple[str, str]:
    row_digest = _sha(_canonical(row))
    stable_id = f"{doc_key}:{index}:{row_digest[:16]}"
    return stable_id, row_digest


def _source_instrument(dataset: str, document: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    source = document.get("source") or {}
    if dataset == "card":
        return {"kind": "card", "institution": source.get("bank"), "label": source.get("label"),
                "suffix": row.get("card_last4") or source.get("suffix")}
    if dataset == "bank":
        return {"kind": "bank_account", "institution": document.get("bank") or source.get("bank"),
                "suffix": row.get("account_last4") or document.get("account_last4")}
    if document.get("kind") == "wallet_statement":
        return {"kind": "wallet", "institution": source.get("bank") or "Paytm",
                "suffix": source.get("suffix") or document.get("account_last4") or None}
    return {"kind": "pay_later", "institution": "Flipkart Pay Later", "suffix": None}


def _collect(data: dict[str, Any], dataset: str) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for document in data.get("documents", []):
        doc_key = str(document.get("doc_key") or document.get("source_document") or "unknown-document")
        for index, row in enumerate(document.get("observations", [])):
            if not isinstance(row, dict):
                continue
            stable_id, digest = _observation_id(doc_key, index, row)
            doc_kind = document.get("kind") or document.get("source", {}).get("kind")
            movement = row.get("movement_type")
            role = None
            if dataset == "wallet-paylater":
                if doc_kind == "wallet_statement":
                    role = movement
                elif movement == "repayment":
                    role = "paylater_repayment"
                elif movement == "posted_charge":
                    role = "paylater_charge"
                elif movement == "fee":
                    role = "paylater_fee"
                elif movement == "unspecified_credit":
                    role = "paylater_unresolved_credit"
            output.append({
                "id": stable_id,
                "row_digest": digest,
                "doc_key": doc_key,
                "index": index,
                "dataset": dataset,
                "document_kind": doc_kind,
                "role": role,
                "date": row.get("txn_date"),
                "amount": str(row.get("amount", "")),
                "currency": str(row.get("currency") or document.get("currency") or ""),
                "direction": str(row.get("direction") or "").lower(),
                "description": str(row.get("description") or ""),
                "reference": str(row.get("reference") or row.get("transaction_reference") or ""),
                "evidence": row.get("evidence") or {},
                "instrument": _source_instrument(dataset, document, row),
                "_text": _evidence_text(row),
                "_row": row,
            })
    return output


def _reference_tokens(item: dict[str, Any]) -> set[str]:
    explicit = str(item.get("reference") or "")
    row = item.get("_row") or {}
    evidence = row.get("evidence") or {}
    explicit += " " + " ".join(str(row.get(k) or evidence.get(k) or "") for k in
                                 ("transaction_reference", "csv_transaction_id", "reference"))
    found = {x for x in re.findall(r"[A-Z0-9]{8,}", explicit.upper())}
    # Narrative-derived IDs count only when a reference/payment marker labels
    # them. This avoids treating phone numbers and order numbers as references.
    for match in re.finditer(r"(?:REF(?:ERENCE)?|PAYMENT|TXN(?:\s*ID)?|TRANSACTION(?:\s*ID)?|UPI)[\s:#/-]*([A-Z0-9]{8,})", item["_text"].upper()):
        found.add(match.group(1))
    return found


def _reference_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return bool(_reference_tokens(a) & _reference_tokens(b))


def _date_delta(a: dict[str, Any], b: dict[str, Any]) -> int | None:
    da, db = _date(a.get("date")), _date(b.get("date"))
    return abs((da - db).days) if da and db else None


def _same_money(a: dict[str, Any], b: dict[str, Any]) -> bool:
    aa, ab = _amount(a.get("amount")), _amount(b.get("amount"))
    return bool(aa is not None and aa == ab and a.get("currency") and a.get("currency") == b.get("currency"))


def _instrument_evidence_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    # The wallet's evidence must name the counterpart institution; merely
    # seeing an issuer name in the counterpart document proves nothing.
    target = a if a["dataset"] == "wallet-paylater" else b
    counterpart = b if target is a else a
    target_text = target["_text"].upper()
    bank_aliases = {
        "ICICI": ("ICICI",), "SBI": ("SBI", "STATE BANK OF INDIA"),
        "AXIS": ("AXIS",), "HDFC": ("HDFC",),
    }
    institution = str(counterpart["instrument"].get("institution") or "").upper()
    for institution_key in bank_aliases:
        if institution_key in institution:
            aliases = bank_aliases[institution_key]
            return any(alias in target_text for alias in aliases)
    if "PAYLATER" in str(target.get("role", "")).upper():
        return "FLIPKART" in target_text or "PAYLATER" in target_text
    return False


def _strong_instrument_identity(a: dict[str, Any], b: dict[str, Any]) -> bool:
    target = a if a["dataset"] == "wallet-paylater" else b
    counterpart = b if target is a else a
    row, evidence = target.get("_row") or {}, target.get("evidence") or {}
    counterpart_suffix = (row.get("counterparty_card_last4") or row.get("counterparty_account_last4")
                          or evidence.get("counterparty_card_last4") or evidence.get("counterparty_account_last4")
                          or evidence.get("destination_account_last4") or evidence.get("funding_card_last4"))
    other_suffix = counterpart["instrument"].get("suffix")
    # A wallet's own account suffix cannot identify the separate funding card
    # or destination bank account. Strong evidence needs a source-explicit
    # counterparty suffix that agrees with the counterpart observation.
    return bool(counterpart_suffix and other_suffix and str(counterpart_suffix) == str(other_suffix))


def _edge(a: dict[str, Any], b: dict[str, Any], relation: str, basis: list[str], *, strong: bool = False,
          amount_delta: Decimal | None = None, date_window_days: int) -> dict[str, Any]:
    return {
        "left_id": a["id"], "right_id": b["id"], "relation": relation,
        "evidence_strength": "strong_reference_instrument_amount" if strong else "weak_suggestion",
        "basis": basis, "date_delta_days": _date_delta(a, b), "date_window_days": date_window_days,
        "left_amount": a["amount"], "right_amount": b["amount"],
        "amount_difference_right_minus_left": str(amount_delta) if amount_delta is not None else "0.00",
        "currency": a["currency"], "status": "proposed_review_only",
        "financial_approval": False,
    }


def _build_edges(targets: list[dict[str, Any]], cards: list[dict[str, Any]], banks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for item in targets:
        role = item.get("role")
        if role == "wallet_funding_from_source":
            if item["direction"] != "credit":
                continue
            # A wallet top-up may be funded by a card. Do not match arbitrary
            # card debits: require an explicit Paytm narrative and a same-day
            # row. Preserve any fee delta as evidence, never as a fee estimate.
            for card in cards:
                if card["direction"] != "debit" or "PAYTM" not in card["description"].upper():
                    continue
                delta_days = _date_delta(item, card)
                if delta_days != 0 or item["currency"] != card["currency"]:
                    continue
                wa, ca = _amount(item["amount"]), _amount(card["amount"])
                if wa is None or ca is None or ca < wa:
                    continue
                delta = ca - wa
                ref = _reference_match(item, card)
                instrument_match = _instrument_evidence_match(item, card)
                basis = ["same_day", "paytm_card_narrative", "opposite_direction"]
                if _same_money(item, card):
                    basis.append("exact_amount_currency")
                else:
                    basis.append("amount_difference_unexplained")
                if ref:
                    basis.append("exact_reference")
                if instrument_match:
                    basis.append("explicit_instrument_match")
                edges.append(_edge(item, card, "wallet_funding_to_card_debit", basis,
                                   strong=ref and instrument_match and _same_money(item, card) and _strong_instrument_identity(item, card), amount_delta=delta,
                                   date_window_days=0))
        elif role == "transfer_out_to_bank":
            if item["direction"] != "debit":
                continue
            for bank in banks:
                if bank["direction"] != "credit" or bank["currency"] != item["currency"]:
                    continue
                delta_days = _date_delta(item, bank)
                if delta_days is None or delta_days > 1:
                    continue
                narrative = bank["description"].upper()
                explicit_paytm = "PAYTM" in narrative or "WALLET" in narrative
                same = _same_money(item, bank)
                ref = _reference_match(item, bank)
                # A transfer's receiving credit must reconcile to its amount.
                # A differing amount is retained only when an exact shared
                # transaction reference directly connects the two records.
                if not same and not ref:
                    continue
                instrument_match = _instrument_evidence_match(item, bank)
                basis = ["opposite_direction", "same_currency", "same_amount" if same else "amount_differs"]
                if explicit_paytm:
                    basis.append("bank_narrative_names_paytm_wallet")
                else:
                    basis.append("amount_and_date_only_no_ownership_assumption")
                if ref:
                    basis.append("exact_reference")
                if instrument_match:
                    basis.append("explicit_instrument_match")
                edges.append(_edge(item, bank, "wallet_transfer_to_bank_credit", basis,
                                   strong=ref and instrument_match and same and _strong_instrument_identity(item, bank), amount_delta=(_amount(bank["amount"]) or Decimal(0)) - (_amount(item["amount"]) or Decimal(0)),
                                   date_window_days=1))
        elif role == "paylater_repayment":
            if item["direction"] != "credit":
                continue
            for other in cards + banks:
                if other["direction"] != "debit" or other["currency"] != item["currency"]:
                    continue
                delta_days = _date_delta(item, other)
                if delta_days is None or delta_days > 3 or not _same_money(item, other):
                    continue
                desc = other["description"].upper()
                named = any(word in desc for word in ("FLIPKART", "PAYLATER", "PAY LATER"))
                ref = _reference_match(item, other)
                instrument_match = _instrument_evidence_match(item, other)
                # An exact payment reference is required for a strong edge.
                basis = ["opposite_direction", "exact_amount_currency", "within_3_days"]
                if named:
                    basis.append("instrument_narrative_names_paylater")
                else:
                    basis.append("date_amount_only_suggestion")
                if ref:
                    basis.append("exact_reference")
                if instrument_match:
                    basis.append("explicit_instrument_match")
                edges.append(_edge(item, other, "paylater_repayment_to_payment_debit", basis,
                                   strong=ref and instrument_match and named and _strong_instrument_identity(item, other), amount_delta=Decimal("0.00"), date_window_days=3))
    return edges


def _mark_graph_status(edges: list[dict[str, Any]]) -> None:
    degree: dict[str, int] = defaultdict(int)
    for edge in edges:
        degree[edge["left_id"]] += 1
        degree[edge["right_id"]] += 1
    for edge in edges:
        if degree[edge["left_id"]] > 1 or degree[edge["right_id"]] > 1:
            edge["status"] = "ambiguous_competing_candidates"
            edge["ambiguity"] = "one_or_both_observations_have_multiple_candidate_links"
        elif edge["evidence_strength"] == "strong_reference_instrument_amount":
            edge["status"] = "unique_strong_proposal_review_required"
        else:
            edge["status"] = "unique_weak_suggestion_review_required"


def _target_assessment(item: dict[str, Any], incident: list[dict[str, Any]]) -> dict[str, Any]:
    role = item.get("role")
    if role == "wallet_funding_from_source":
        treatment = "funding_or_cash_movement; not a purchase; do not add alongside any downstream wallet purchase"
        reason = "wallet statement says added to wallet from ICICI Bank; bank/card source matching is still a proposal"
    elif role == "transfer_out_to_bank":
        treatment = "internal wallet-to-bank cash movement; not a purchase"
        reason = "wallet statement identifies a transfer to State Bank of India; bank credit counterpart is not approved"
    elif role == "paylater_charge":
        treatment = "candidate purchase; not approved or counted"
        reason = "Pay Later statement labels a posted charge; underlying source purchase evidence remains unreviewed"
    elif role == "paylater_fee":
        treatment = "fee; not a purchase; retain separately from any posted charge"
        reason = "Pay Later statement labels a usage fee"
    elif role == "paylater_repayment":
        treatment = "repayment cash movement; not additional purchase spending"
        reason = "Pay Later statement labels a payment; no matching external debit is confirmed"
    elif role == "paylater_unresolved_credit":
        treatment = "unresolved positive credit; do not treat as purchase, refund, or repayment without direct evidence"
        reason = "meaning of the INR 499 credit is unknown"
    else:
        treatment = "unclassified; excluded from any approved total"
        reason = "source row has no recognized movement type"
    if not incident:
        reason += "; no bounded cross-source candidate found"
    return {"observation_id": item["id"], "role": role, "accounting_treatment_proposal": treatment,
            "reason": reason, "candidate_edge_ids": [f"{e['left_id']}|{e['right_id']}" for e in incident],
            "financial_approval": False}


def _public_observation(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def build_matching(card_data: dict[str, Any], bank_data: dict[str, Any], wallet_data: dict[str, Any],
                   input_hashes: dict[str, str] | None = None, matcher_sha256: str | None = None) -> dict[str, Any]:
    cards = _collect(card_data, "card")
    banks = _collect(bank_data, "bank")
    targets = _collect(wallet_data, "wallet-paylater")
    edges = _build_edges(targets, cards, banks)
    _mark_graph_status(edges)
    incidents: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in edges:
        incidents[edge["left_id"]].append(edge)
        incidents[edge["right_id"]].append(edge)
    review_rows = [_target_assessment(x, incidents.get(x["id"], [])) for x in targets]
    result = {
        "version": MATCHING_VERSION,
        "snapshot_sha256": _sha(_canonical({"inputs": input_hashes or {}, "matcher_sha256": matcher_sha256 or "synthetic"})),
        "matcher_sha256": matcher_sha256,
        "input_sha256": input_hashes or {},
        "scope": {"target_observations": len(targets), "card_observations": len(cards), "bank_observations": len(banks)},
        "observations": [_public_observation(x) for x in targets + cards + banks],
        "candidate_links": sorted(edges, key=lambda e: (e["left_id"], e["right_id"])),
        "target_assessments": review_rows,
        "financial_approval": False,
        "accepted_spending": False,
        "accounting_totals": None,
    }
    # Stable key names consumed by the staging CLI/reporting layer.
    result["proposals"] = result["candidate_links"]
    result["target_outcomes"] = result["target_assessments"]
    return result


def stage_matches(root: Path) -> dict[str, Any]:
    """Validate fixed candidate inputs, then write private JSON/report artifacts."""
    root = Path(root)
    payloads: dict[str, bytes] = {}
    parsed: dict[str, dict[str, Any]] = {}
    for filename in INPUT_FILES:
        path = root / filename
        raw = path.read_bytes()
        payloads[filename] = raw
        parsed[filename] = json.loads(raw)
    _validate_private_sources(root, parsed)
    hashes = {name: _sha(payload) for name, payload in payloads.items()}
    matcher_hash = _sha_file(Path(__file__).resolve())
    out_path = root / "matching-candidates.json"
    if out_path.exists():
        previous = json.loads(out_path.read_text())
        if previous.get("input_sha256") != hashes:
            raise ValueError("stale matching snapshot: source candidate input hash changed")
    result = build_matching(parsed["card_candidates.json"], parsed["bank_candidates.json"],
                            parsed["wallet-paylater-candidates.json"], hashes, matcher_hash)
    _atomic_private_write(out_path, json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    _atomic_private_write(root / "matching-report.md", render_report(result))
    return result


def _validate_private_sources(root: Path, parsed: dict[str, dict[str, Any]]) -> None:
    archive_path = root / "archive_manifest.json"
    expected_archive = _sha_file(archive_path) if archive_path.exists() else None
    declared_archives = {data.get("archive_manifest_sha256") for data in parsed.values()
                         if data.get("archive_manifest_sha256")}
    if expected_archive and declared_archives != {expected_archive}:
        raise ValueError("stale source snapshot: candidate archive manifest hash does not match current archive")
    if declared_archives and not expected_archive:
        raise ValueError("stale source snapshot: archive manifest file is missing")
    for filename, data in parsed.items():
        for document in data.get("documents", []):
            original_sha = document.get("original_sha256")
            original_path = document.get("original_path")
            if original_sha and original_path:
                source_path = (root / original_path).resolve()
                try:
                    source_path.relative_to(root.resolve())
                except ValueError as exc:
                    raise ValueError(f"unsafe candidate source path in {filename}") from exc
                if not source_path.is_file() or _sha_file(source_path) != original_sha:
                    raise ValueError(f"stale source snapshot: original source hash mismatch in {filename}")
            extraction_sha = document.get("extraction_sha256")
            if extraction_sha and original_sha:
                extraction_path = root / "evidence" / str(original_sha) / "extraction.json"
                if not extraction_path.is_file() or _sha_file(extraction_path) != extraction_sha:
                    raise ValueError(f"stale source snapshot: extraction hash mismatch in {filename}")


def _atomic_private_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
        os.chmod(path, 0o600)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def render_report(result: dict[str, Any]) -> str:
    assessments = result["target_assessments"]
    edges = result["candidate_links"]
    lines = [
        "# Wallet and Pay Later cross-source matching candidates", "",
        "Private staging output. These are source-linked proposals and unresolved observations, not an audit, approval, or accepted spending ledger.", "",
        f"- Matcher version: `{result['version']}`",
        f"- Snapshot SHA-256: `{result['snapshot_sha256']}`",
        f"- Wallet/Pay Later observations: {len(assessments)}",
        f"- Proposed cross-source links: {len(edges)}",
        f"- Strong reference/instrument/amount links: {sum(e['evidence_strength'] == 'strong_reference_instrument_amount' for e in edges)}",
        f"- Ambiguous candidate links: {sum(e['status'] == 'ambiguous_competing_candidates' for e in edges)}",
        "- Financial approval: **false**",
        "- Accepted spending: **false**",
        "- Spending totals: not computed", "",
        "## Target rows", "",
        "| Row | Date | Amount | Type | Proposed accounting treatment | Match status / reason |",
        "|---|---|---:|---|---|---|",
    ]
    observation_by_id = {x["id"]: x for x in result["observations"]}
    edge_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for edge in edges:
        edge_by_id[edge["left_id"]].append(edge)
        edge_by_id[edge["right_id"]].append(edge)
    for item in assessments:
        obs = observation_by_id[item["observation_id"]]
        incident = edge_by_id.get(item["observation_id"], [])
        if incident:
            status = "; ".join(sorted({edge["status"] for edge in incident}))
            status += ": " + item["reason"]
        else:
            status = "unmatched: " + item["reason"]
        label = f"`{obs['doc_key'][:12]}…` row {obs['index']} (`{obs['id']}`)"
        treatment = item["accounting_treatment_proposal"].replace("|", "\\|")
        lines.append(f"| {label} | {obs['date']} | {obs['amount']} {obs['currency']} | {item['role']} | {treatment} | {status} |")
    lines += ["", "## Proposed links", ""]
    if not edges:
        lines.append("No bounded cross-source candidates were found.")
    for edge in edges:
        left, right = observation_by_id[edge["left_id"]], observation_by_id[edge["right_id"]]
        lines.append(
            f"- `{edge['relation']}`: `{left['id']}` ↔ `{right['id']}`; {edge['status']}; "
            f"basis: {', '.join(edge['basis'])}; amount difference (right − left): "
            f"{edge['amount_difference_right_minus_left']} {edge['currency']}; date window ≤{edge['date_window_days']} day(s)."
        )
    lines += ["", "## Unresolved controls", "",
              "- Same-day Paytm card charges can have unexplained amount differences from wallet funding. No percentage or fee amount is inferred.",
              "- Same-date/equal-amount observations are not collapsed. Candidate competition is evaluated across the full edge graph; competing edges remain ambiguous.",
              "- Wallet funding and wallet transfers are distinct roles and cannot match each other. Card credits, bank debits, unrelated card debits, and unmatched equal amounts are excluded by type/direction guards.",
              "- The INR 499 Pay Later positive credit remains unresolved unless a direct cross-source reference is found.",
              "- No account ownership is inferred from institution wording. A suffix is preserved only when present in source rows.",
              "- All source observations remain unverified candidates; this report does not sum spend or imply financial approval.", ""]
    return "\n".join(lines)

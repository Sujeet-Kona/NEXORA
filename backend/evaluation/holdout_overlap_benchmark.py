"""Unseen synthetic-document holdout for chunk-overlap retrieval experiments.

The corpus is generated at runtime as real DOCX files and passed through
NEXORA's document extractor and production chunker. Its facts are deliberately
synthetic and must not be presented as real enterprise policy data.
"""

from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from backend.evaluation.benchmark import evaluate_config
from backend.evaluation.dataset import (
    DOCX_CONTENT_TYPE,
    CorpusChunk,
    EvaluationCase,
    ground_truth_chunk_ids,
)
from backend.services.bm25_service import BM25Index
from backend.services.document_chunking import DEFAULT_CHUNK_SIZE, split_document
from backend.services.document_extraction import extract_document


# Each question is independently worded from its evidence sentence. These
# records are synthetic holdout facts, not claims about real organizations.
_HOLDOUT_DOCUMENTS = {
    "lab_asset_maintenance.docx": [
        ("What vibration reading triggers a maintenance inspection?",
         "A vibration reading above 4.5 millimeters per second triggers a maintenance inspection.",
         "above 4.5 millimeters per second"),
        ("How frequently are precision instruments calibrated?",
         "Precision instruments must be calibrated every 180 days.",
         "every 180 days"),
        ("Which lubricant is approved for the primary spindle?",
         "The primary spindle requires ISO VG 46 synthetic lubricant.",
         "ISO VG 46 synthetic lubricant"),
        ("How long may a critical spare part remain out of stock?",
         "Critical spare parts must be replenished within 36 hours.",
         "within 36 hours"),
        ("What must happen before maintenance on energized equipment?",
         "Maintenance on energized equipment requires an approved isolation permit.",
         "approved isolation permit"),
    ],
    "vendor_onboarding.docx": [
        ("Which identifier must a new supplier submit for tax verification?",
         "A new supplier must submit a validated tax registration number.",
         "validated tax registration number"),
        ("What is checked before a vendor bank account is activated?",
         "Vendor bank details require an independent account-holder verification.",
         "independent account-holder verification"),
        ("Who signs off on a high-risk supplier?",
         "The procurement director must approve every high-risk supplier.",
         "procurement director"),
        ("How often is a vendor service agreement reviewed?",
         "Vendor service agreements are reviewed every 12 months.",
         "every 12 months"),
        ("What is the minimum notice period for a planned vendor outage?",
         "Vendors must provide 10 business days of notice for planned outages.",
         "10 business days"),
    ],
    "data_retention.docx": [
        ("How long are equipment telemetry records retained?",
         "Equipment telemetry records are retained for 24 months.",
         "24 months"),
        ("What is the retention period for access audit logs?",
         "Access audit logs are retained for 12 months.",
         "12 months"),
        ("Within what period must an approved deletion request be completed?",
         "Approved data deletion requests must be completed within 30 days.",
         "within 30 days"),
        ("How long are encrypted backup snapshots retained?",
         "Encrypted backup snapshots are retained for 90 days.",
         "90 days"),
        ("What happens to records covered by a legal hold?",
         "Records under legal hold must be preserved until the hold is formally released.",
         "preserved until the hold is formally released"),
    ],
    "incident_response.docx": [
        ("How quickly must a critical incident be acknowledged?",
         "Critical incidents must be acknowledged within 15 minutes.",
         "within 15 minutes"),
        ("What is the target time to isolate a compromised workstation?",
         "A compromised workstation must be isolated within 30 minutes.",
         "within 30 minutes"),
        ("How is collected digital evidence protected against alteration?",
         "Collected digital evidence is recorded with a cryptographic SHA-256 hash.",
         "cryptographic SHA-256 hash"),
        ("When is the incident review due after containment?",
         "The incident postmortem is due within five business days after containment.",
         "five business days"),
        ("Who coordinates communication during a severity-one incident?",
         "The incident commander coordinates all severity-one incident communication.",
         "incident commander"),
    ],
    "warehouse_cold_chain.docx": [
        ("What temperature range is required for the chilled storage zone?",
         "The chilled storage zone must remain between 2 and 8 degrees Celsius.",
         "between 2 and 8 degrees Celsius"),
        ("When should a temperature excursion be escalated?",
         "A temperature excursion lasting more than 15 minutes must be escalated.",
         "more than 15 minutes"),
        ("How frequently are warehouse temperature probes calibrated?",
         "Warehouse temperature probes are calibrated every quarter.",
         "every quarter"),
        ("How long are cold-chain monitoring logs kept?",
         "Cold-chain monitoring logs are retained for 18 months.",
         "18 months"),
        ("What is the required action for a shipment with an unresolved excursion?",
         "A shipment with an unresolved temperature excursion must be quarantined.",
         "must be quarantined"),
    ],
    "energy_monitoring.docx": [
        ("How often does the energy platform sample meter readings?",
         "The energy platform samples meter readings every five minutes.",
         "every five minutes"),
        ("How much historical data defines the energy baseline?",
         "The energy baseline uses the preceding 30 days of readings.",
         "preceding 30 days"),
        ("What consumption increase triggers an energy alert?",
         "An energy alert is triggered by consumption 12 percent above baseline.",
         "12 percent above baseline"),
        ("How frequently are reference meters calibrated?",
         "Reference meters are calibrated once every year.",
         "once every year"),
        ("At what time is the daily energy summary published?",
         "The daily energy summary is published at 8 AM local time.",
         "8 AM local time"),
    ],
    "access_review.docx": [
        ("How often must standard user access be reviewed?",
         "Standard user access must be reviewed once every quarter.",
         "once every quarter"),
        ("What is the maximum age of a privileged-access approval?",
         "Privileged-access approvals expire after 30 days.",
         "after 30 days"),
        ("How soon must access be disabled after an employee leaves?",
         "Departing employee access must be disabled within four hours.",
         "within four hours"),
        ("Who confirms that a team member still needs their assigned access?",
         "The employee's direct manager must provide an access attestation.",
         "direct manager"),
        ("How long can a temporary access exception remain active?",
         "A temporary access exception may remain active for seven days.",
         "seven days"),
    ],
    "shipment_tracking.docx": [
        ("At which stage is the first tracking scan mandatory?",
         "The first shipment tracking scan is mandatory at dispatch.",
         "at dispatch"),
        ("Which device reports temperature during refrigerated transit?",
         "Refrigerated shipments use a calibrated wireless temperature logger.",
         "calibrated wireless temperature logger"),
        ("When must an absent tracking event be investigated?",
         "A missing tracking event must be investigated after 20 minutes.",
         "after 20 minutes"),
        ("How often are shipment status records reconciled?",
         "Shipment status records are reconciled once each day.",
         "once each day"),
        ("How long are shipment tracking records retained?",
         "Shipment tracking records are retained for 180 days.",
         "180 days"),
    ],
}


def _write_holdout_docx(path: Path, facts: list[tuple[str, str, str]]) -> None:
    document = Document()
    document.add_heading(path.stem.replace("_", " ").title(), level=1)
    for index, (_question, evidence, _anchor) in enumerate(facts):
        document.add_paragraph(evidence)
        if index < len(facts) - 1:
            # Long neutral paragraphs make chunk boundaries meaningful while
            # remaining unrelated to the labelled evidence facts.
            document.add_paragraph(
                ("Synthetic operational background without answer facts. " * 18)
            )
    document.save(path)


def _build_holdout(
    root: Path,
    chunk_overlap: int,
) -> tuple[list[CorpusChunk], list[EvaluationCase]]:
    chunks: list[CorpusChunk] = []
    cases: list[EvaluationCase] = []
    next_chunk_id = 1

    for document_name, facts in _HOLDOUT_DOCUMENTS.items():
        path = root / document_name
        _write_holdout_docx(path, facts)
        extracted = extract_document(
            filename=path.name,
            content_type=DOCX_CONTENT_TYPE,
            content=path.read_bytes(),
        )
        spans = split_document(
            extracted,
            chunk_size=DEFAULT_CHUNK_SIZE,
            chunk_overlap=chunk_overlap,
        )
        for chunk_index, span in enumerate(spans):
            chunks.append(
                CorpusChunk(
                    id=next_chunk_id,
                    document_id=len(cases) // 5 + 1,
                    document_name=document_name,
                    chunk_index=chunk_index,
                    text=span.text,
                    page_start=span.page_start,
                    page_end=span.page_end,
                )
            )
            next_chunk_id += 1

        for question, _evidence, anchor in facts:
            cases.append(
                EvaluationCase(
                    question=question,
                    document=document_name,
                    anchor=anchor,
                    expected=(anchor,),
                )
            )

    return chunks, cases


def run() -> None:
    overlaps = (0, 150, 300, 400, 600)
    with TemporaryDirectory(prefix="nexora-rag-holdout-") as directory:
        root = Path(directory)
        print("Corpus type: generated synthetic DOCX holdout")
        print("Documents:", len(_HOLDOUT_DOCUMENTS))
        print("Questions:", sum(map(len, _HOLDOUT_DOCUMENTS.values())))
        print("Chunk size:", DEFAULT_CHUNK_SIZE)
        print("Overlap | Chunks | Recall@1 | Recall@5 | Recall@10 | Prec@10 | nDCG@10 | MRR")

        for overlap in overlaps:
            chunks, cases = _build_holdout(root, overlap)
            ground_truths = [
                ground_truth_chunk_ids(chunks, case)
                for case in cases
            ]
            missing = [
                case.question
                for case, relevant in zip(cases, ground_truths)
                if not relevant
            ]
            if missing:
                raise RuntimeError(
                    f"Holdout evidence was split or lost at overlap={overlap}: "
                    + "; ".join(missing)
                )

            index = BM25Index(chunks)
            rankings = [
                [
                    chunk.id
                    for chunk, _score in index.search(
                        case.question,
                        limit=10,
                    )
                ]
                for case in cases
            ]
            metrics = evaluate_config(
                f"overlap_{overlap}",
                rankings,
                ground_truths,
            )
            print(
                f"{overlap:>7} | {len(chunks):>6} | "
                f"{metrics['recall_1']:.4f} | "
                f"{metrics['recall_5']:.4f} | "
                f"{metrics['recall_10']:.4f} | "
                f"{metrics['precision_10']:.4f} | "
                f"{metrics['ndcg_10']:.4f} | "
                f"{metrics['mrr']:.4f}"
            )


if __name__ == "__main__":
    run()

from researchos.contracts import Claim, ReportDraft
from researchos.evidence.ledger import Ledger
from researchos.evidence.report import discard_invalid, invalid_claims, references
from researchos.tools.local import LocalCorpus, default_corpus


def test_s05_stable_evidence_and_snapshot_verification():
    ledger = Ledger()
    fixture = LocalCorpus.load(default_corpus()).documents[0]
    evidence_id = ledger.register("task-1", fixture)
    assert ledger.register("task-2", fixture) == evidence_id
    assert len(ledger.sources) == len(ledger.snapshots) == len(ledger.evidence) == 1
    assert ledger.verifies(evidence_id)
    item = ledger.evidence[evidence_id]
    ledger.evidence[evidence_id] = item.model_copy(update={"exact_span": "篡改的片段"})
    assert not ledger.verifies(evidence_id)
    assert not ledger.verifies("phantom")


def test_s05_claim_validation_drops_unlocatable_and_uncited_facts():
    ledger = Ledger()
    fixture = LocalCorpus.load(default_corpus()).documents[0]
    good = ledger.register("task", fixture)
    draft = ReportDraft(
        summary_claims=(
            Claim(claim_id="fact", kind="fact", text="无引用"),
            Claim(claim_id="made-up", kind="fact", text="假", evidence_ids=("made-up",)),
            Claim(claim_id="grounded", kind="fact", text="摘录", evidence_ids=(good,)),
        )
    )
    invalid = invalid_claims(draft, ledger)
    assert invalid.keys() == {"fact", "made-up"}
    cleaned = discard_invalid(draft, invalid)
    assert tuple(claim.claim_id for claim in cleaned.summary_claims) == ("grounded",)
    assert references(cleaned, ledger)[0].evidence.evidence_id == good

"""Attach layout hints without changing a citation or exposing an uncited neighbor."""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from hashlib import sha256

from researchos.contracts import Claim, Evidence
from researchos.evidence.ledger import pdf_page_identity
from researchos.evidence.row_conditions import CONDITION_GAP, ambiguous_pair
from researchos.tools.local import Fixture
from researchos.tools.row_alignment import IndentedRow, detect_indents, eligible_lines


class RowContext:
    """Lazy, run-local inspection of the pinned page containing the excerpt."""

    def __init__(
        self,
        documents: Sequence[Fixture],
        read: Callable[[str, str], bytes | None],
        *,
        check: Callable[[], None] | None = None,
    ) -> None:
        self.read = read
        self.check = check
        self.pages = {
            pdf_page_identity(doc)[2]: doc
            for doc in documents
            if doc.pdf and doc.pdf.table_index is None and eligible_lines(doc.text)
        }
        self.rows: dict[str, tuple[IndentedRow, ...]] = {}
        self.bound: dict[str, tuple[Evidence, tuple[tuple[str, str | None], ...]]] = {}

    def _load(self, evidence: Sequence[Evidence]) -> None:
        needed: dict[tuple[str, str], dict[int, str]] = defaultdict(dict)
        for item in evidence:
            key = item.snapshot_id
            if key in self.rows or key not in self.pages or item.locator.table_index is not None:
                continue
            doc = self.pages[key]
            pdf = doc.pdf
            assert pdf
            if (
                item.locator.page == pdf.page
                and item.exact_span == doc.text[item.locator.start : item.locator.end]
            ):
                needed[pdf.paper_id, pdf.sha256][pdf.page] = key
        for (paper, digest), pages in needed.items():
            if self.check:
                self.check()
            data = self.read(paper, digest)
            found = (
                detect_indents(
                    data,
                    {number: self.pages[key].text for number, key in pages.items()},
                    check=self.check,
                )
                if data and sha256(data).hexdigest() == digest
                else {}
            )
            for number, key in pages.items():
                self.rows[key] = found.get(number, ())

    def annotate(self, evidence: Sequence[Evidence], excerpts: Sequence[dict[str, object]]) -> None:
        self._load(evidence)
        for item, payload in zip(evidence, excerpts, strict=True):
            loc = item.locator
            doc = self.pages.get(item.snapshot_id)
            if (
                doc is None
                or doc.pdf is None
                or loc.table_index is not None
                or loc.page != doc.pdf.page
                or item.exact_span != doc.text[loc.start : loc.end]
                or payload.get("evidence_id") != item.evidence_id
                or payload.get("text") != item.exact_span
            ):
                continue
            hints = []
            for row in self.rows.get(item.snapshot_id, ()):
                if loc.start <= row.start < row.end <= loc.end:
                    hints.append(
                        {
                            "line": doc.text[row.start : row.end],
                            "above": doc.text[row.previous_start : row.previous_end]
                            if loc.start <= row.previous_start < row.previous_end <= row.start
                            else None,
                        }
                    )
            if hints:
                payload["indented_rows"] = hints
                self.bound[item.evidence_id] = (
                    item,
                    tuple((hint["line"] or "", hint["above"]) for hint in hints),
                )

    def comparison_gaps(
        self, claims: Iterable[Claim], evidence: Mapping[str, Evidence]
    ) -> dict[str, str]:
        """Check only bound rows. Never initiate PDF reads from a local post-check."""
        if not self.bound:
            return {}
        gaps = {}
        for claim in claims:
            if claim.kind not in ("fact", "inference"):
                continue
            cited = [evidence[key].exact_span for key in claim.evidence_ids if key in evidence]
            for key in claim.evidence_ids:
                bound = self.bound.get(key)
                if not bound or bound[0] != evidence.get(key):
                    continue
                if ambiguous_pair(claim.text, bound[0].exact_span, bound[1], cited):
                    gaps[claim.claim_id] = CONDITION_GAP
                    break
        return gaps

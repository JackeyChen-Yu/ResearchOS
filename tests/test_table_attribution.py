"""Local advisory checks on synthetic pages and the actual ledger identity format."""

from hashlib import sha256

import pytest

from researchos.contracts import Claim
from researchos.evidence.ledger import Ledger
from researchos.evidence.table_attribution import table_warnings
from researchos.persistence.library import page_documents
from researchos.tools.local import Hit

HEADER = "Unit COUNT FEE Latency"
ROW = "Vector (pro) 14.0K 1.28M 24.80"
CAPTION = "Table 11. Measurements across independent settings."
SECTION = "6.1 Further analysis"
PAGE = "\n".join(
    [
        "As shown in Table 9, the previous settings were different.",
        HEADER,
        "Square 22.1K 2.56M 45.21",
        ROW,
        "Round 10.0K 4.15M 44.78",
        CAPTION,
        SECTION,
    ]
)
CLAIM = "表 9 中 Vector 行的 COUNT 为 14.0K，FEE 为 1.28M。"


def material(page=PAGE, text=CLAIM, *, start=0, end=None):
    ledger = Ledger()
    docs = page_documents("a" * 32, "Fixture", sha256(page.encode()).hexdigest(), ["", page])
    (doc,) = docs
    hit = Hit(document=doc, start=start, end=end, matched_terms=(), score=1)
    key = ledger.register_pdf("search", hit)
    assert ledger.verifies(key)
    claim = Claim(claim_id="unit", kind="fact", text=text, evidence_ids=(key,))
    return claim, ledger


def warnings(*args, **kwargs):
    claim, ledger = material(*args, **kwargs)
    return table_warnings(iter([claim]), ledger.evidence, ledger.snapshots)


@pytest.mark.parametrize(
    "text",
    [
        CLAIM,
        "Table 9, Vector row has a FEE of 1.28M for 14.0K.",
        "表 9 中 Vector 一行末尾截断；该表还列出 Vector 的 COUNT 为 14.0K、FEE 为 1.28M。",
    ],
)
def test_prose_mention_does_not_override_a_bound_row_and_no_uncited_text_is_returned(text):
    # The first two values are entirely visible. Neither the final digits nor
    # the body of the footer may escape through the advisory message.
    claim, ledger = material(text=text, end=PAGE.index("24.80") + 3)
    held = ledger.snapshot()
    found = table_warnings([claim], ledger.evidence, ledger.snapshots)
    assert set(found) == {"unit"}
    assert all(s in found["unit"] for s in ("归属待核对", "表 9", "第 2 页", "表 11"))
    assert not any(s in found["unit"] for s in ("24.80", "independent", "Vector", "14.0K"))
    assert held == ledger.snapshot()
    assert not warnings(text=text.replace("9", "11"))


@pytest.mark.parametrize(
    "page",
    [
        PAGE.replace(HEADER + "\n", ""),
        PAGE.replace(HEADER, "Here are the final results"),
        PAGE.partition(CAPTION)[0],
        PAGE.replace(CAPTION, "We refer to Table 11. Measurements follow."),
        PAGE.replace(CAPTION, "Table 11. Measurements (continued)."),
        PAGE.replace(HEADER, "Continued from page 1.\n" + HEADER),
        PAGE.replace(HEADER, "Table 9. Data.\n" + HEADER),
        PAGE.replace(CAPTION, "Unrelated paragraph.\n" + CAPTION),
        PAGE.replace(SECTION, "Another 24.1K 7.11M 24.80"),
        PAGE.replace(SECTION, ""),
        PAGE.replace("2.56M", "2.56G"),
        PAGE.replace("Round", "Vector"),
        PAGE.replace("Table 11.", "Table 11 discusses"),
        PAGE.replace("Table 11.", "Table 11.1."),
        PAGE.replace("\n" + CAPTION, "\n\n" + CAPTION),
        PAGE.replace(HEADER, "Table S9. Earlier results.\n" + HEADER),
        ROW + "\n" + PAGE,
    ],
)
def test_unbound_or_ambiguous_page_layout_is_not_a_conflict(page):
    assert not warnings(page)


@pytest.mark.parametrize(
    "text",
    [
        CLAIM.replace("表 9", "表 9.1"),
        CLAIM.replace("表 9", "表 9a"),
        CLAIM.replace("表 9", "不是表 9"),
        CLAIM + "另见表 7。",
        CLAIM.replace("Vector", "Square"),
        CLAIM.replace("14.0K", "114.0K"),
        CLAIM.replace("14.0K", "14.0M"),
        CLAIM.replace("14.0K", "-14.0K"),
        CLAIM.replace("14.0K", "14.0K。其他实验的指标"),
        CLAIM.replace("COUNT", "重复").replace("FEE", "结果"),
        CLAIM.replace("Vector 行", "Vector"),
        CLAIM.replace("表 9", "表 9 到 11"),
        CLAIM.replace("表 9", "表 9 和表 11"),
        "表 9 中 Square 行为 22.1K。Vector 结果的 FEE 为 1.28M，COUNT 为 14.0K。",
        "表 9 中 Vector 行只有两项。另一实验报告 Vector 的 COUNT 为 14.0K、FEE 为 1.28M。",
    ],
)
def test_ambiguous_label_or_unsupported_row_or_values_abstain(text):
    assert not warnings(text=text)


def test_a_snapshot_cannot_supply_missing_row_values_or_a_missing_header():
    assert not warnings(start=PAGE.index(ROW))
    assert not warnings(end=PAGE.index("1.28M") + 3)
    assert not warnings(end=PAGE.index(ROW) - 1)


def test_only_an_exact_single_reference_to_an_original_page_is_eligible():
    claim, ledger = material()
    (key,) = claim.evidence_ids
    (page_id,) = ledger.snapshots
    item = ledger.evidence[key]
    page = ledger.snapshots[page_id]
    for update in (
        {"kind": "limitation"},
        {"kind": "inference"},
        {"kind": "proposal"},
        {"evidence_ids": (key, "another")},
        {"evidence_ids": ("unknown",)},
    ):
        assert not table_warnings(
            [claim.model_copy(update=update)], ledger.evidence, ledger.snapshots
        )
    for drift in (
        {"source_id": "foreign"},
        {"evidence_id": "foreign"},
        {"scope": "abstract"},
        {"locator": item.locator.model_copy(update={"table_index": 1})},
        {"locator": item.locator.model_copy(update={"page": 1})},
        {"exact_span": "changed"},
    ):
        assert not table_warnings([claim], {key: item.model_copy(update=drift)}, ledger.snapshots)
    for mismatch in (
        {"version": "pdf-page-1"},
        {"snapshot_id": "foreign"},
        {"source_id": "foreign"},
        {"content_hash": "0" * 64},
        {"provider": "search_arxiv"},
        {"text": PAGE.replace("Table 11", "Table 12")},
    ):
        assert not table_warnings(
            [claim], ledger.evidence, {page_id: page.model_copy(update=mismatch)}
        )
    assert not table_warnings([claim], ledger.evidence, {})
    assert warnings()

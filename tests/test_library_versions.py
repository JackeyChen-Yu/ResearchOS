"""Version-pinned originals, edited metadata and historical link consistency."""

import pytest
from test_library import ROOT, app_client
from test_pdf_research import pdf

from researchos.persistence.library import Library, LibraryConflict, LibraryPaper

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
ARXIV = "2401.00789"
URL = "https://arxiv.org/abs/" + ARXIV


def bookmark(version="v1", **extra):
    return LibraryPaper(
        title=f"arXiv {ARXIV}{version}",
        arxiv_id=ARXIV + version,
        canonical_url=URL + version,
        **extra,
    )


def test_manual_add_reports_conflicting_versions_and_unversioned_alias_is_idempotent(tmp_path):
    with app_client(tmp_path) as api:
        old = api.post(ROOT, json={"identifier": ARXIV + "v1"}).json()
        for id_ in (ARXIV + "v2", URL + "v2", "10.48550/arXiv." + ARXIV + "v2"):
            response = api.post(ROOT, json={"identifier": id_})
            assert response.status_code == 409
            assert "版本" in response.json()["detail"]
        for id_ in (ARXIV, ARXIV + "v1"):
            assert api.post(ROOT, json={"identifier": id_}).json() == old
        assert api.get(ROOT).json() == [old]


def test_pin_unversioned_bookmark_only_if_pdf_not_yet_attached(tmp_path):
    lib = Library(tmp_path)
    first = lib.add(bookmark("", notes="preserve"))
    pinned = lib.add(bookmark())
    assert pinned.id == first.id and pinned.arxiv_id == ARXIV + "v1"
    assert pinned.title == f"arXiv {ARXIV}v1" and pinned.notes == "preserve"
    assert lib.get(first.id) == pinned
    alternate = Library(tmp_path / "other")
    record = alternate.add(bookmark(""))
    saved = alternate.put_pdf(pdf("Unversioned text"), paper_id=record.id)
    with pytest.raises(LibraryConflict, match="版本"):
        alternate.add(bookmark())
    assert alternate.get(record.id) == saved


@pytest.mark.parametrize("custom", [True, False])
def test_confirmed_original_updates_only_the_related_link_and_placeholder(tmp_path, custom):
    lib = Library(tmp_path)
    initial = bookmark(notes="notes", tags=("checked",))
    if custom:
        initial = initial.model_copy(update={"title": "Edited title"})
    entry = lib.add(initial)
    content = pdf("Example query for document")
    updated = lib.put_pdf(
        content, paper_id=entry.id, revision=entry.revision, arxiv_version=ARXIV + "v2"
    )
    assert updated.arxiv_id == ARXIV + "v2" and updated.canonical_url == URL + "v2"
    assert updated.title == ("Edited title" if custom else f"arXiv {ARXIV}v2")
    assert updated.notes == "notes" and updated.tags == ("checked",)
    assert lib.get(entry.id) == updated
    assert all(str(doc.canonical_url) == URL + "v2" for doc in lib.corpus((entry.id,)).documents)
    with pytest.raises(LibraryConflict, match="版本"):
        lib.put_pdf(content, paper_id=entry.id, arxiv_version=ARXIV + "v3")
    assert lib.get(entry.id) == updated


@pytest.mark.parametrize("identifier", ["2401.00790v2", "wrong", ARXIV])
def test_conflicting_or_invalid_version_never_writes_blob(tmp_path, identifier):
    library = Library(tmp_path)
    old = library.add(bookmark())
    with pytest.raises(LibraryConflict):
        library.put_pdf(pdf("Other"), paper_id=old.id, arxiv_version=identifier)
    assert library.get(old.id) == old and not old.has_pdf


def test_doi_link_and_old_readonly_mismatch(tmp_path):
    library = Library(tmp_path)
    doi = "https://doi.org/10.1234/test"
    assert (
        bookmark().model_copy(update={"canonical_url": doi}).at_version(ARXIV + "v2").canonical_url
        == doi
    )
    old = bookmark().model_copy(update={"arxiv_id": ARXIV + "v2"})
    with pytest.raises(LibraryConflict, match="不一致"):
        library.add(old)
    with library._db(write=True) as db:
        library._save(db, old)
    restored = library.get(old.id)
    assert restored.canonical_url == URL + "v2" and restored.title == f"arXiv {ARXIV}v2"
    assert restored == library.get(old.id)


@pytest.mark.parametrize("suffix", ["v0", "v01", "v1234567"])
def test_invalid_arxiv_alias_never_occupies_a_bookmark(tmp_path, suffix):
    with app_client(tmp_path) as api:
        for identifier in (ARXIV + suffix, "10.48550/arXiv." + ARXIV + suffix, URL + suffix):
            assert api.post(ROOT, json={"identifier": identifier}).status_code == 422
        assert api.get(ROOT).json() == []


def test_pinned_doi_tracks_download_and_journal_metadata_is_not_mixed(tmp_path):
    library = Library(tmp_path)
    alias = "10.48550/arxiv." + ARXIV
    paper = library.add(bookmark(doi=alias + "v1"))
    saved = library.put_pdf(pdf("New text"), paper_id=paper.id, arxiv_version=ARXIV + "v2")
    assert saved.doi == alias + "v2" and library.find(doi=alias + "v1") is None
    assert library.find(doi=alias + "v2") == saved
    assert bookmark(doi=alias).at_version(ARXIV + "v2").doi == alias
    other = Library(tmp_path / "other")
    original = other.add(bookmark(doi="10.1234/one"))
    assert original.at_version(ARXIV + "v2").doi == original.doi
    with pytest.raises(LibraryConflict, match="DOI"):
        other.add(bookmark(doi="10.1234/two", abstract="do not mix"), from_report=True)
    assert other.get(original.id) == original


def test_download_cannot_attach_old_bytes_after_another_tab_pins_a_version(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    entry = library.add(bookmark(""))

    def download(*args, **kwargs):
        library.add(bookmark("v1"))
        return pdf("No longer the same bookmark")

    monkeypatch.setattr("researchos.api.library.download_pdf", download)
    with app_client(tmp_path) as api:
        response = api.post(f"{ROOT}/{entry.id}/download", json={"allow_external": True})
        assert response.status_code == 409
        updated = library.get(entry.id)
        assert updated.arxiv_id == ARXIV + "v1" and not updated.has_pdf

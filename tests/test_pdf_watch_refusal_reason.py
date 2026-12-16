"""The library keeps the reason why the watcher refused a candidate for a PDF."""

from pathlib import Path

import pytest
from pypdf import PdfWriter

from adsfolio.config import Config
from adsfolio.pdf.classification import saved_identify_refusal
from adsfolio.pdf.files import sha256_file
from adsfolio.pdf.identifier import PdfIdentifier
from adsfolio.pdf.identify_settings import IdentifySettings
from adsfolio.pdf.identity import UnverifiedIdentityError
from adsfolio.pdf.readiness import IDENTIFY_REFUSAL_KEY, WATCH_PENDING_KEY
from adsfolio.pdf.registry import open_registry_state
from adsfolio.pdf.rename_settings import RenameSettings
from adsfolio.pdf.renamer import PdfRenamer
from adsfolio.pdf.watch_session import ArrivalIdentity, WatchEvent, WatchState
from adsfolio.pdf.watcher import PdfWatcher

REASON = (
    "download.pdf: Candidate 2023A&A...674A...1G needs review. "
    "DOI 10.1051/0004-6361/202243940 matches the PDF metadata, page 1, and "
    "provider, but the document titles differ."
)


@pytest.fixture
def arrival(monkeypatch, tmp_path):
    monkeypatch.setattr(
        Config, "get_config_dir", classmethod(lambda cls: tmp_path / "config")
    )
    root = tmp_path / "library"
    root.mkdir()
    source = root / "download.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with source.open("wb") as handle:
        writer.write(handle)
    state = open_registry_state(root)
    stat = source.stat()
    state.registry.upsert_file(
        root=root,
        relative_path=source.name,
        current_path=source.name,
        sha256=sha256_file(source),
        size_bytes=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        status="unresolved",
        metadata={WATCH_PENDING_KEY: True},
    )
    event = WatchEvent(
        root=root,
        session_id="test",
        identity=ArrivalIdentity(stat.st_dev, stat.st_ino, None, 0),
        path=source,
        state=WatchState.DETECTED,
    )
    yield root, source, state, event
    state.close()


def _process(monkeypatch, arrival, failure: Exception | None):
    """Run one watch event whose identification finds no accepted record."""
    root, source, state, event = arrival
    identifier = PdfIdentifier(client=None)

    def resolve_many(paths, **_kwargs):
        identifier.identity_failures.clear()
        if failure is not None:
            identifier.identity_failures[Path(paths[0])] = failure
        return {Path(path): None for path in paths}

    monkeypatch.setattr(identifier, "resolve_many", resolve_many)
    outcome = PdfWatcher(identifier, PdfRenamer()).process_event(
        event, state, RenameSettings(template="{bibcode}"), IdentifySettings()
    )
    record = state.registry.find_file_by_current_path(root, source.name)
    return outcome, record


def test_refusal_reason_is_saved_with_the_unresolved_pdf(monkeypatch, arrival):
    outcome, record = _process(monkeypatch, arrival, UnverifiedIdentityError(REASON))

    assert outcome.event.state is WatchState.FAILED
    assert outcome.message == REASON
    assert record["status"] == "unresolved"
    assert record["metadata"][IDENTIFY_REFUSAL_KEY] == {
        "sha256": record["sha256"],
        "reason": REASON,
    }
    assert saved_identify_refusal(record) == REASON


def test_check_without_a_candidate_replaces_an_earlier_reason(monkeypatch, arrival):
    _process(monkeypatch, arrival, UnverifiedIdentityError(REASON))

    outcome, record = _process(monkeypatch, arrival, None)

    assert outcome.event.state is WatchState.UNRESOLVED
    assert record["metadata"][IDENTIFY_REFUSAL_KEY]["reason"] == ""
    assert saved_identify_refusal(record) == ""

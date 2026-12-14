"""Exercise external-reference intake and mixed export through Click."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from adsfolio.cli.commands import main
from adsfolio.pdf.catalog import PdfCatalog


def test_import_edit_export_without_pdf_or_token(tmp_path: Path) -> None:
    runner = CliRunner()
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite")]
    imported = runner.invoke(
        main,
        [*args, "import", "--source", "google-scholar"],
        input="@book{SomeKey, title={An {ADS}-external book}, author={Smith, A}, year={2025}, publisher={Example}}",
    )
    assert imported.exit_code == 0, imported.output
    listed = runner.invoke(main, [*args, "list", "--json"])
    assert listed.exit_code == 0, listed.output
    record = json.loads(listed.output)[0]
    assert record["cite_key"] == "SomeKey"
    assert record["bibcode"] is None
    assert record["attachments"] == []
    assert record["source"] == "google-scholar"
    edited = runner.invoke(
        main, [*args, "edit", str(record["id"]), "--field", "title=Corrected title"]
    )
    assert edited.exit_code == 0, edited.output
    output = tmp_path / "references.bib"
    exported = runner.invoke(main, [*args, "export", "--all", "-o", str(output)])
    assert exported.exit_code == 0, exported.output
    text = output.read_text()
    assert "SomeKey" in text
    assert "Corrected title" in text
    assert "publisher" in text.lower()
    assert "Example" in text


def test_manual_add_and_export_with_existing_ads_document(tmp_path: Path) -> None:
    catalog_path = tmp_path / "catalog.sqlite"
    catalog = PdfCatalog(catalog_path)
    try:
        catalog.observe_file(
            tmp_path,
            "ads.pdf",
            sha256=None,
            size_bytes=1,
            mtime_ns=1,
            metadata={
                "bibcode": "2025ApJ...999....1S",
                "title": ["ADS paper"],
                "author": ["Smith, A"],
                "year": "2025",
                "pub": "The Astrophysical Journal",
            },
        )
    finally:
        catalog.close()
    runner = CliRunner()
    args = ["reference", "--catalog", str(catalog_path)]
    added = runner.invoke(
        main,
        [
            *args,
            "add",
            "--key",
            "External2025",
            "--type",
            "misc",
            "--field",
            "title=External work",
        ],
    )
    assert added.exit_code == 0, added.output
    output = runner.invoke(main, [*args, "export", "--all"])
    assert output.exit_code == 0, output.output
    assert "2025ApJ...999....1S" in output.output
    assert "External2025" in output.output
    assert "ADS paper" in output.output
    assert "External work" in output.output


def test_failed_export_preserves_existing_destination(tmp_path: Path) -> None:
    output = tmp_path / "references.bib"
    output.write_text("Keep this bibliography.")
    result = CliRunner().invoke(
        main,
        [
            "reference",
            "--catalog",
            str(tmp_path / "catalog.sqlite"),
            "export",
            "123",
            "-o",
            str(output),
        ],
    )
    assert result.exit_code != 0
    assert output.read_text() == "Keep this bibliography."


def test_preview_does_not_save_references(tmp_path: Path) -> None:
    runner = CliRunner()
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite")]
    preview = runner.invoke(
        main, [*args, "import", "--preview"], input="@misc{Key,title={Preview title}}"
    )
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.output)[0]["fields"]["title"] == "Preview title"
    listed = runner.invoke(main, [*args, "list", "--json"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output) == []


def test_export_requires_explicit_selection(tmp_path: Path) -> None:
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite"), "export"]
    runner = CliRunner()
    for selection in ([], ["1", "--all"]):
        result = runner.invoke(main, [*args, *selection])
        assert result.exit_code == 2
        assert "Supply reference IDs or --all" in result.output


def test_duplicate_fields_and_conflicting_edits_are_reported(tmp_path: Path) -> None:
    runner = CliRunner()
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite")]
    duplicate = runner.invoke(
        main,
        [*args, "add", "--key", "Key", "--field", "title=One", "--field", "TITLE=Two"],
    )
    assert duplicate.exit_code != 0
    assert "more than once" in duplicate.output
    conflict = runner.invoke(
        main, [*args, "edit", "1", "--field", "title=One", "--remove-field", "title"]
    )
    assert conflict.exit_code == 2
    assert "set and removed" in conflict.output


def test_attach_existing_pdf_without_moving_it(tmp_path: Path) -> None:
    runner = CliRunner()
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite")]
    added = runner.invoke(
        main, [*args, "add", "--key", "Key", "--field", "title=Local report"]
    )
    assert added.exit_code == 0, added.output
    document_id = added.output.split()[0]
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    attached = runner.invoke(main, [*args, "attach", document_id, str(pdf)])
    assert attached.exit_code == 0, attached.output
    listed = runner.invoke(main, [*args, "list", "--json"])
    assert listed.exit_code == 0, listed.output
    assert len(json.loads(listed.output)[0]["attachments"]) == 1
    assert pdf.read_bytes() == b"%PDF-1.4\n"


def test_check_reports_old_keys_from_an_aux_file(tmp_path: Path) -> None:
    catalog_path = tmp_path / "catalog.sqlite"
    catalog = PdfCatalog(catalog_path)
    try:
        catalog.observe_file(
            tmp_path,
            "published.pdf",
            sha256=None,
            size_bytes=1,
            mtime_ns=1,
            metadata={
                "bibcode": "2024ApJ...960...12M",
                "alternate_bibcode": ["2023arXiv230112345M"],
                "title": ["Published paper"],
                "author": ["Muñoz, Olga"],
                "year": "2024",
                "pub": "The Astrophysical Journal",
            },
        )
    finally:
        catalog.close()
    runner = CliRunner()
    args = ["reference", "--catalog", str(catalog_path)]
    template = "{first_author_initials}_{bibcode}"
    styled = runner.invoke(
        main, [*args, "keys", "--ads", "template", "--template", template]
    )
    assert styled.exit_code == 0, styled.output
    (tmp_path / "chapter.aux").write_text(
        "\\relax\n\\citation{MuñozO_2024ApJ...960...12M}\n", encoding="utf-8"
    )
    aux = tmp_path / "main.aux"
    aux.write_text(
        "\\relax\n"
        "\\citation{MunozO_2024ApJ...960...12M,MunozO_2023arXiv230112345M}\n"
        "\\citation{Book2020}\n"
        "\\citation{*}\n"
        "\\@input{chapter.aux}\n",
        encoding="utf-8",
    )
    checked = runner.invoke(main, [*args, "check", str(aux)])
    assert checked.exit_code == 0, checked.output
    assert "4 cited keys: 1 current, 2 old, 1 not in the library." in checked.output
    current = "MunozO_2024ApJ...960...12M"
    assert f"MunozO_2023arXiv230112345M -> {current}" in checked.output
    assert f"MuñozO_2024ApJ...960...12M -> {current}" in checked.output
    assert "  Book2020" in checked.output


def test_check_rejects_an_aux_file_without_citations(tmp_path: Path) -> None:
    aux = tmp_path / "main.aux"
    aux.write_text("\\relax\n", encoding="utf-8")
    result = CliRunner().invoke(
        main,
        ["reference", "--catalog", str(tmp_path / "c.sqlite"), "check", str(aux)],
    )
    assert result.exit_code == 1
    assert "no \\citation lines" in result.output


class _FakeExport:
    def __init__(self, entries: dict[str, str] | Exception) -> None:
        self.entries = entries
        self.requests: list[list[str]] = []

    def export_entries(self, bibcodes: list[str]) -> dict[str, str]:
        self.requests.append(list(bibcodes))
        if isinstance(self.entries, Exception):
            raise self.entries
        return self.entries


def _ads_catalog(tmp_path: Path) -> Path:
    catalog_path = tmp_path / "catalog.sqlite"
    catalog = PdfCatalog(catalog_path)
    try:
        catalog.observe_file(
            tmp_path,
            "thesis.pdf",
            sha256=None,
            size_bytes=1,
            mtime_ns=1,
            metadata={
                "bibcode": "2025PhDT.........1S",
                "title": ["A thesis"],
                "author": ["Smith, A"],
                "year": "2025",
                "pub": "Ph.D. Thesis",
            },
        )
    finally:
        catalog.close()
    return catalog_path


def _fake_client(monkeypatch, export: _FakeExport) -> None:
    import adsfolio.client

    class FakeClient:
        def __init__(self, token=None) -> None:
            self.export = export

        def close(self) -> None:
            pass

    monkeypatch.setattr(adsfolio.client, "ADSClient", FakeClient)


def test_export_fetch_ads_saves_entries_and_skips_unchanged_file(
    tmp_path: Path, monkeypatch
) -> None:
    export = _FakeExport(
        {
            "2025PhDT.........1S": "@PHDTHESIS{2025PhDT.........1S,\n"
            "  title = {A thesis},\n  school = {Example University},\n}"
        }
    )
    _fake_client(monkeypatch, export)
    args = ["reference", "--catalog", str(_ads_catalog(tmp_path))]
    output = tmp_path / "references.bib"
    runner = CliRunner()
    first = runner.invoke(
        main, [*args, "export", "--all", "--fetch-ads", "-o", str(output)]
    )
    assert first.exit_code == 0, first.output
    assert "@PHDTHESIS" in output.read_text()
    assert "Example University" in output.read_text()
    second = runner.invoke(
        main, [*args, "export", "--all", "--fetch-ads", "-o", str(output)]
    )
    assert second.exit_code == 0, second.output
    assert export.requests == [["2025PhDT.........1S"]]
    assert "is up to date" in second.output


def test_export_fetch_ads_failure_keeps_the_existing_file(
    tmp_path: Path, monkeypatch
) -> None:
    import requests

    _fake_client(monkeypatch, _FakeExport(requests.ConnectionError("offline")))
    output = tmp_path / "references.bib"
    output.write_text("old master\n", encoding="utf-8")
    result = CliRunner().invoke(
        main,
        [
            "reference",
            "--catalog",
            str(_ads_catalog(tmp_path)),
            "export",
            "--all",
            "--fetch-ads",
            "-o",
            str(output),
        ],
    )
    assert result.exit_code == 1
    assert "No file was written" in result.output
    assert output.read_text() == "old master\n"


def test_export_leaves_out_abstract_like_the_desktop_export(tmp_path: Path) -> None:
    runner = CliRunner()
    args = ["reference", "--catalog", str(tmp_path / "catalog.sqlite")]
    imported = runner.invoke(
        main,
        [*args, "import"],
        input="@misc{Key2025, title={T}, abstract={Long text}, adsnote={Note}}",
    )
    assert imported.exit_code == 0, imported.output
    default = runner.invoke(main, [*args, "export", "--all"])
    assert default.exit_code == 0, default.output
    assert "Long text" not in default.output
    assert "Note" not in default.output
    kept = runner.invoke(main, [*args, "export", "--all", "--leave-out", ""])
    assert "Long text" in kept.output
    assert "Note" in kept.output


def _watch(catalog_path: Path, output: Path, monkeypatch, steps, *extra: str):
    """Run ``reference watch`` and call one step in place of each sleep.

    The last step must raise `KeyboardInterrupt` to stop the command.
    """
    import adsfolio.reference_cli

    pending = iter(steps)
    monkeypatch.setattr(
        adsfolio.reference_cli.time, "sleep", lambda seconds: next(pending)()
    )
    return CliRunner().invoke(
        main,
        [
            "reference",
            "--catalog",
            str(catalog_path),
            "watch",
            "-o",
            str(output),
            *extra,
        ],
    )


def _import_external(catalog_path: Path, text: str) -> None:
    """Import BibTeX through a second catalog connection, as the app would."""
    from adsfolio.references import LocalReferences

    catalog = PdfCatalog(catalog_path)
    try:
        LocalReferences(catalog).import_bibtex(text)
    finally:
        catalog.close()


def _stop() -> None:
    raise KeyboardInterrupt


def test_watch_exports_only_after_catalog_changes(tmp_path: Path, monkeypatch) -> None:
    catalog_path = tmp_path / "catalog.sqlite"
    _import_external(catalog_path, "@misc{First2025, title={First paper}}")
    output = tmp_path / "references.bib"
    seen: list[str] = []

    def add_second() -> None:
        seen.append(output.read_text())
        _import_external(catalog_path, "@misc{Second2025, title={Second paper}}")

    steps = [add_second, lambda: None, lambda: seen.append(output.read_text()), _stop]
    result = _watch(catalog_path, output, monkeypatch, steps)
    assert result.exit_code == 0, result.output
    assert "First2025" in seen[0]
    assert "Second2025" not in seen[0]
    assert "First2025" in seen[1]
    assert "Second2025" in seen[1]
    # One export at the start and one after the import. Unchanged checks write nothing.
    assert result.output.count("Exported") == 2
    assert "Stopped watching." in result.output


def test_watch_exports_again_after_a_key_style_change(
    tmp_path: Path, monkeypatch
) -> None:
    from adsfolio.citekeys import KeyPolicy, KeyStyle
    from adsfolio.config import Config

    catalog_path = _ads_catalog(tmp_path)
    output = tmp_path / "references.bib"
    seen: list[str] = []

    def change_style() -> None:
        seen.append(output.read_text())
        Config.save_key_policy(
            KeyPolicy(ads=KeyStyle.TEMPLATE, template="{first_author_surname}{year}")
        )

    steps = [change_style, lambda: seen.append(output.read_text()), _stop]
    result = _watch(catalog_path, output, monkeypatch, steps)
    assert result.exit_code == 0, result.output
    assert "{2025PhDT.........1S," in seen[0]
    assert "{Smith2025," in seen[1]


def test_watch_keeps_the_old_file_on_a_key_problem_and_recovers(
    tmp_path: Path, monkeypatch
) -> None:
    from adsfolio.citekeys import KeyPolicy, KeyStyle
    from adsfolio.config import Config
    from adsfolio.references import LocalReferences

    Config.save_key_policy(KeyPolicy(ads=KeyStyle.MANUAL))
    catalog_path = _ads_catalog(tmp_path)
    output = tmp_path / "references.bib"
    output.write_text("old master\n", encoding="utf-8")
    seen: list[str] = []

    def set_key() -> None:
        seen.append(output.read_text())
        catalog = PdfCatalog(catalog_path)
        try:
            library = LocalReferences(catalog)
            library.set_cite_key(library.export_ids()[0], "Smith2025Thesis")
        finally:
            catalog.close()

    steps = [set_key, lambda: seen.append(output.read_text()), _stop]
    result = _watch(catalog_path, output, monkeypatch, steps)
    assert result.exit_code == 0, result.output
    assert seen[0] == "old master\n"
    assert "keeps its old text" in result.output
    assert "Set a key with" in result.output
    assert "{Smith2025Thesis," in seen[1]


def test_watch_fetch_ads_failure_keeps_the_file_and_keeps_watching(
    tmp_path: Path, monkeypatch
) -> None:
    import requests

    export = _FakeExport(requests.ConnectionError("offline"))
    _fake_client(monkeypatch, export)
    catalog_path = _ads_catalog(tmp_path)
    output = tmp_path / "references.bib"
    output.write_text("old master\n", encoding="utf-8")
    steps = [lambda: None, _stop]
    result = _watch(catalog_path, output, monkeypatch, steps, "--fetch-ads")
    assert result.exit_code == 0, result.output
    assert "Could not get ADS BibTeX" in result.output
    assert output.read_text() == "old master\n"
    # The unchanged catalog does not start a second ADS request.
    assert export.requests == [["2025PhDT.........1S"]]


def test_watch_fetch_ads_saves_entries_and_writes_once(
    tmp_path: Path, monkeypatch
) -> None:
    export = _FakeExport(
        {
            "2025PhDT.........1S": "@PHDTHESIS{2025PhDT.........1S,\n"
            "  title = {A thesis},\n  school = {Example University},\n}"
        }
    )
    _fake_client(monkeypatch, export)
    catalog_path = _ads_catalog(tmp_path)
    output = tmp_path / "references.bib"
    steps = [lambda: None, lambda: None, _stop]
    result = _watch(catalog_path, output, monkeypatch, steps, "--fetch-ads")
    assert result.exit_code == 0, result.output
    assert "@PHDTHESIS" in output.read_text()
    assert export.requests == [["2025PhDT.........1S"]]
    assert result.output.count("Exported") == 1

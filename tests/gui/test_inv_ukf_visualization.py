"""GUI visualization tests for converted investigations (inv_ukf-style data).

A converted dataset such as ``investigations/inv_ukf`` stores each study as a
**bare ISA-JSON study dict** (top-level ``assays`` / ``materials`` /
``studyFactors``, no ``studies`` wrapper) with:

* factor values carrying ``unit`` annotations (``2 micromolar``),
* ``derivesFrom`` as a single reference **dict** instead of a list,
* assays annotated with OBI ontology accessions (``OBI_0000916`` FACS, ...),
* physical ``files/original/`` + ``files/converted/`` sets (converted files
  with ``*_metadata.json`` sidecars).

These tests build a miniature dataset of that shape and assert the studies,
materials, files and assays pages surface the information instead of losing
or crashing on it (regression coverage for the inv_ukf GUI review).
"""

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui


def _find(window, test_id):
    from gui.agent_tools.ids import find_by_test_id

    widget = find_by_test_id(window, test_id)
    assert widget is not None, f"missing testId {test_id}"
    return widget


def _process_events():
    from PyQt6.QtWidgets import QApplication

    QApplication.processEvents()


def _bare_study(study_id: str, title: str, description: str, factors, sources, samples, assays):
    """Build a bare study dict exactly like the inv_ukf converter writes it."""
    return {
        "@id": f"#study/{study_id}",
        "filename": f"studies/{study_id}",
        "identifier": study_id,
        "title": title,
        "description": description,
        "submissionDate": "2026-11-23",
        "publicReleaseDate": "",
        "publications": [],
        "people": [],
        "assays": assays,
        "materials": {
            "sources": sources,
            "samples": samples,
            "otherMaterials": [],
        },
        "protocols": [],
        "processSequence": [],
        "characteristicCategories": [
            {
                "@id": "#characteristic_category/organism",
                "characteristicType": {"annotationValue": "organism"},
            }
        ],
        "unitCategories": [],
        "studyFactors": factors,
        "comments": [],
    }


def _factor(factor_id: str, name: str, annotation: str, accession: str) -> dict:
    return {
        "@id": factor_id,
        "factorName": name,
        "factorType": {
            "annotationValue": annotation,
            "termSource": "CHEBI",
            "termAccession": accession,
        },
    }


def _sample(sample_id: str, name: str, source_id: str, factor_values: list) -> dict:
    # inv_ukf quirk: derivesFrom is a single reference dict, not a list.
    return {
        "@id": sample_id,
        "name": name,
        "characteristics": [],
        "derivesFrom": {"@id": source_id},
        "factorValues": factor_values,
    }


def _fv(factor_id: str, value: str, unit=None) -> dict:
    value_obj = {"annotationValue": value}
    if unit is not None:
        value_obj["unit"] = unit
    return {"category": {"@id": factor_id}, "value": value_obj}


def _facs_assay() -> dict:
    return {
        "@id": "#assay/assay_E1_facs",
        "filename": "assays/assay_E1_facs",
        "name": "Flow cytometry (FACS) analysis - E1",
        "measurementType": {
            "annotationValue": "flow cytometry assay",
            "termSource": "OBI",
            "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
        },
        "technologyType": {
            "annotationValue": "flow cytometry",
            "termSource": "OBI",
            "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
        },
        "technologyPlatform": "",
        "dataFiles": [
            {
                "@id": "#data/assay_E1_facs_file_1",
                "name": "MZ_DAPI_311024_Ctrl_lebend.fcs",
                "filename": "MZ_DAPI_311024_Ctrl_lebend.fcs",
                "type": "Raw Data File",
                "comments": [
                    {"name": "Original file", "value": "true"},
                    {"name": "File format", "value": "fcs"},
                    {"name": "derivedFromSample", "value": "#sample/1"},
                ],
            }
        ],
    }


def _build_inv_ukf_dataset(root: Path) -> Path:
    """Create investigations/inv_ukf with two inv_ukf-style studies."""
    inv_dir = root / "investigations" / "inv_ukf"
    for study_id, title, extra_samples, assays in (
        (
            "study_E1",
            "E1: Multi-assay analysis on muller_cell with treatments: Positive control",
            [],
            [_facs_assay()],
        ),
        (
            "study_E2",
            "E2: Multi-assay analysis on retinal_explant",
            [
                _sample(
                    "#sample/3",
                    "Sample_Sorafenib_50",
                    "#source/1",
                    [
                        _fv("#factor/treatment", "Sorafenib"),
                        _fv(
                            "#factor/concentration",
                            "50",
                            {
                                "annotationValue": "micromolar",
                                "termSource": "UO",
                                "termAccession": "http://purl.obolibrary.org/obo/UO_0000026",
                            },
                        ),
                        _fv("#factor/donor", "D03"),
                    ],
                )
            ],
            [],
        ),
    ):
        study_dir = inv_dir / "studies" / study_id
        study_dir.mkdir(parents=True, exist_ok=True)
        samples = [
            _sample(
                "#sample/1",
                "Sample_Positive control_positive",
                "#source/1",
                [
                    _fv("#factor/treatment", "Positive control"),
                    _fv("#factor/control_type", "positive"),
                    _fv(
                        "#factor/concentration",
                        "2",
                        {
                            "annotationValue": "micromolar",
                            "termSource": "UO",
                            "termAccession": "http://purl.obolibrary.org/obo/UO_0000026",
                        },
                    ),
                ],
            ),
            _sample(
                "#sample/2",
                "Sample_Control",
                "#source/1",
                [
                    _fv("#factor/treatment", "Control"),
                    _fv("#factor/control_type", "control"),
                ],
            ),
        ] + extra_samples
        study = _bare_study(
            study_id,
            title,
            f"This study covers experiment {study_id[-2:]} from the BILLARD project.",
            factors=[
                _factor(
                    "#factor/treatment",
                    "treatment compound",
                    "chemical substance",
                    "http://purl.obolibrary.org/obo/CHEBI_59999",
                ),
                _factor(
                    "#factor/concentration",
                    "concentration",
                    "concentration",
                    "http://purl.obolibrary.org/obo/PATO_0000033",
                ),
                _factor(
                    "#factor/control_type",
                    "control_type",
                    "chemical substance",
                    "http://purl.obolibrary.org/obo/CHEBI_59999",
                ),
                _factor(
                    "#factor/donor",
                    "donor",
                    "donor",
                    "http://purl.obolibrary.org/obo/OBI_0000031",
                ),
            ],
            sources=[
                {
                    "@id": "#source/1",
                    "name": "Source_muller_cell",
                    "characteristics": [],
                }
            ],
            samples=samples,
            assays=assays,
        )
        with open(study_dir / "study.json", "w", encoding="utf-8") as f:
            json.dump(study, f, indent=2)

        # Physical file sets: original + converted (with a metadata sidecar).
        original = study_dir / "files" / "original"
        converted = study_dir / "files" / "converted"
        original.mkdir(parents=True, exist_ok=True)
        converted.mkdir(parents=True, exist_ok=True)
        (original / "MZ_DAPI_311024_Ctrl_lebend.fcs").write_bytes(b"fcs-data")
        (original / "Eylea.czi").write_bytes(b"czi-data")
        (converted / "MZ_DAPI_311024_Ctrl_lebend.csv").write_bytes(b"csv,data")
        (converted / "Eylea.tiff").write_bytes(b"tiff-data")
        with open(converted / "Eylea_metadata.json", "w", encoding="utf-8") as f:
            json.dump(
                {
                    "file_type": "czi",
                    "format": "ZISRAW",
                    "conversion": {
                        "library": "existing_tiff",
                        "note": "TIFF already exists alongside CZI - no conversion needed",
                        "output_file": "Eylea.tiff",
                    },
                },
                f,
            )

    return inv_dir


@pytest.fixture
def inv_ukf_dataset(tmp_path):
    """A miniature inv_ukf-style investigation under the isolated root.

    ``tests/conftest.py::_isolate_directory_manager`` points DirectoryManager
    at ``tmp_path``, so the window discovers ``tmp_path/investigations/inv_ukf``.
    """
    return _build_inv_ukf_dataset(tmp_path)


def _select_study(window, study_id):
    window.set_investigation("inv_ukf")
    window.set_study(study_id)
    _process_events()


class TestStudiesPage:
    """Study list + study detail view surface the converted metadata."""

    def test_tree_shows_study_titles(self, main_window, inv_ukf_dataset):
        window = main_window
        window._navigate_to_page("studies")
        _process_events()

        tree = window.pages["studies"].tree
        assert tree.topLevelItemCount() == 1
        inv_item = tree.topLevelItem(0)
        assert inv_item.childCount() == 2
        first = inv_item.child(0)
        # Title must be visible next to the study id (bare study dicts carry
        # it under "title", not "study_name").
        assert first.text(0).startswith("study_E1 - ")
        assert "muller_cell" in first.text(0)

    def test_study_details_show_factors_samples_assays_and_file_counts(
        self, main_window, inv_ukf_dataset
    ):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("studies")
        _process_events()

        window.pages["studies"]._show_study_details("inv_ukf", "study_E1")
        _process_events()
        text = window.pages["studies"].details_browser.toPlainText()

        # Factor categories with observed values (incl. concentration + unit)
        assert "Factors (4):" in text
        assert "treatment compound" in text
        assert "Positive control" in text
        assert "2 micromolar" in text
        # Samples section with per-sample factor values
        assert "Samples (2):" in text
        assert "Sample_Positive control_positive" in text
        assert "control_type=positive" in text
        # Assays with ontology accessions
        assert "Assays (1):" in text
        assert "Flow cytometry (FACS) analysis - E1" in text
        assert "OBI_0000916" in text
        # File counts from disk (original vs converted sets)
        assert "Files on disk:" in text
        assert "Original files: 2" in text
        assert "Converted files: 3" in text


class TestMaterialsPage:
    """Samples render with factor values; search + scope work across studies."""

    def test_samples_render_with_factor_values(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("materials")
        _process_events()

        table = _find(window, "page.materials.materialsTable")
        # 1 source + 2 samples (regression: derivesFrom-as-dict used to crash
        # the refresh midway and truncate the table).
        assert table.rowCount() == 3

        header_texts = [
            table.horizontalHeaderItem(col).text() for col in range(table.columnCount())
        ]
        assert "Factor Values" in header_texts
        factor_col = header_texts.index("Factor Values")

        row_texts = [
            table.item(row, factor_col).text() for row in range(table.rowCount())
        ]
        joined = " | ".join(row_texts)
        assert "treatment=Positive control" in joined
        assert "concentration=2 micromolar" in joined
        assert "control_type=positive" in joined

    def test_search_filters_by_factor_value(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("materials")
        _process_events()

        table = _find(window, "page.materials.materialsTable")
        search = _find(window, "page.materials.searchField")
        assert table.rowCount() == 3

        search.setText("Positive control")
        _process_events()
        assert table.rowCount() == 1
        assert "Positive control" in table.item(0, 0).text()

        search.setText("no-such-material")
        _process_events()
        assert table.rowCount() == 0

    def test_all_studies_scope_shows_every_sample(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("materials")
        _process_events()

        scope = _find(window, "page.materials.scopeCombo")
        table = _find(window, "page.materials.materialsTable")

        scope.setCurrentText("All studies in investigation")
        _process_events()
        # study_E1: 1 source + 2 samples; study_E2: 1 source + 3 samples
        assert table.rowCount() == 7

        header_texts = [
            table.horizontalHeaderItem(col).text() for col in range(table.columnCount())
        ]
        study_col = header_texts.index("Study")
        study_ids = {table.item(row, study_col).text() for row in range(table.rowCount())}
        assert study_ids == {"study_E1", "study_E2"}

        # Search spans the factor values of every study (donor lives only in E2)
        search = _find(window, "page.materials.searchField")
        search.setText("D03")
        _process_events()
        assert table.rowCount() == 1
        assert "Sorafenib" in table.item(0, 0).text()


class TestFilesPage:
    """Original vs converted file sets are visible per study."""

    def test_original_and_converted_sets_render(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("files")
        _process_events()

        tree = _find(window, "page.files.fileTree")
        group_labels = [
            tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())
        ]
        assert any(label.startswith("Original Files") for label in group_labels)
        assert any(label.startswith("Converted Files") for label in group_labels)

        original = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).text(0).startswith("Original Files")
        )
        converted = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).text(0).startswith("Converted Files")
        )
        assert original.text(0).endswith("(2)")
        # 2 converted outputs + 1 *_metadata.json sidecar
        assert converted.text(0).endswith("(3)")

        # ISA-JSON linkage is carried on the rows (assay + sample).
        original_names = {
            original.child(i).text(0) for i in range(original.childCount())
        }
        assert "MZ_DAPI_311024_Ctrl_lebend.fcs" in original_names
        fcs_row = next(
            original.child(i)
            for i in range(original.childCount())
            if original.child(i).text(0) == "MZ_DAPI_311024_Ctrl_lebend.fcs"
        )
        assert "facs" in fcs_row.text(2).lower()
        assert fcs_row.text(4) == "Original"

        # Converted rows show the conversion status and sidecar provenance.
        converted_names = {
            converted.child(i).text(0) for i in range(converted.childCount())
        }
        assert "Eylea.tiff" in converted_names
        tiff_row = next(
            converted.child(i)
            for i in range(converted.childCount())
            if converted.child(i).text(0) == "Eylea.tiff"
        )
        assert tiff_row.text(4) == "✓ Converted"

    def test_summary_label_counts_sets(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("files")
        _process_events()

        summary = _find(window, "page.files.summaryLabel")
        text = summary.text()
        assert "2 original" in text
        assert "3 converted" in text

    def test_nested_original_attachments_render(self, main_window, inv_ukf_dataset):
        """inv_inm nests attachment originals under files/original/attachments/.

        A flat iterdir() skipped that directory and displayed
        "Original Files (0)" for every INM study.
        """
        study_dir = inv_ukf_dataset / "studies" / "study_E1"
        nested = study_dir / "files" / "original" / "attachments"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "sheet.xlsx").write_bytes(b"xlsx-data")

        study_json = study_dir / "study.json"
        study = json.loads(study_json.read_text(encoding="utf-8"))
        study["assays"][0]["dataFiles"].append(
            {
                "@id": "#data/assay_E1_facs_file_2",
                "name": "attachments/sheet.xlsx",
                "filename": "attachments/sheet.xlsx",
                "type": "Derived Data File",
                "comments": [
                    {"name": "Original file", "value": "true"},
                    {"name": "File format", "value": "xlsx"},
                ],
            }
        )
        study_json.write_text(json.dumps(study, indent=2), encoding="utf-8")

        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("files")
        _process_events()

        tree = _find(window, "page.files.fileTree")
        original = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).text(0).startswith("Original Files")
        )
        assert original.text(0).endswith("(3)")
        nested_row = next(
            original.child(i)
            for i in range(original.childCount())
            if original.child(i).text(0) == "sheet.xlsx"
        )
        # Linked through the nested "attachments/..." ISA dataFile name.
        assert "assay" in nested_row.text(2).lower()

    def test_excel_sidecar_links_converted_csv(self, main_window, inv_ukf_dataset):
        """An Excel sidecar names its output as ``csv_file`` (inv_inm)."""
        study_dir = inv_ukf_dataset / "studies" / "study_E1"
        nested = study_dir / "files" / "original" / "attachments"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "sheet.xlsx").write_bytes(b"xlsx-data")
        (study_dir / "files" / "converted" / "sheet.csv").write_bytes(b"a,b")
        (study_dir / "files" / "converted" / "sheet_metadata.json").write_text(
            json.dumps(
                {
                    "source_file": "staging\\inv_inm\\INM1_X\\attachments\\sheet.xlsx",
                    "file_type": "excel",
                    "conversion": {"csv_file": "sheet.csv", "library": "openpyxl"},
                }
            ),
            encoding="utf-8",
        )

        study_json = study_dir / "study.json"
        study = json.loads(study_json.read_text(encoding="utf-8"))
        study["assays"][0]["dataFiles"].append(
            {
                "@id": "#data/assay_E1_facs_file_3",
                "name": "attachments/sheet.xlsx",
                "filename": "attachments/sheet.xlsx",
                "type": "Derived Data File",
                "comments": [],
            }
        )
        study_json.write_text(json.dumps(study, indent=2), encoding="utf-8")

        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("files")
        _process_events()

        tree = _find(window, "page.files.fileTree")
        converted = next(
            tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())
            if tree.topLevelItem(i).text(0).startswith("Converted Files")
        )
        csv_row = next(
            converted.child(i)
            for i in range(converted.childCount())
            if converted.child(i).text(0) == "sheet.csv"
        )
        assert "assay" in csv_row.text(2).lower()


class TestAssaysPage:
    """Assays show their human names and OBI ontology terms."""

    def test_assay_row_shows_name_and_ontology_terms(self, main_window, inv_ukf_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("assays")
        _process_events()

        table = _find(window, "page.assays.assaysTable")
        assert table.rowCount() == 1

        header_texts = [
            table.horizontalHeaderItem(col).text() for col in range(table.columnCount())
        ]
        name_col = header_texts.index("Assay Name")
        ontology_col = header_texts.index("Ontology ID")
        technology_col = header_texts.index("Technology Type")
        type_col = header_texts.index("Type")

        # The human assay name wins over the @id fragment derivation.
        assert table.item(0, name_col).text() == "Flow cytometry (FACS) analysis - E1"
        assert table.item(0, type_col).text() == "flow cytometry assay"
        assert table.item(0, ontology_col).text() == "OBI_0000916"
        assert "flow cytometry" in table.item(0, technology_col).text()
        assert "OBI_0000916" in table.item(0, technology_col).text()

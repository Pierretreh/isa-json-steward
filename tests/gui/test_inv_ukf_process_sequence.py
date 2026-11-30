"""Process Sequence page regression tests for converted (inv_ukf-style) data.

Converted datasets store a **bare ISA-JSON study dict** (no ``studies``
wrapper) whose ``processSequence`` entries carry:

* ``executesProtocol`` as ``{"@id": "<protocol name>"}`` with **no** ``name``
  key (the old loader blanked the protocol reference),
* ``parameterValues`` with ``category.parameterName.annotationValue`` and
  optional ``unit`` annotations,
* ``inputs`` / ``outputs`` as ``{"@id": "#sample/..."}`` /
  ``{"@id": "#data/..."}`` references (data files live in the assay's
  ``dataFiles``, not in ``materials``),
* **no execution status** at all.

The page must render the real names/parameters and must never fall back to
the old ``"Pending"`` / ``"Unknown"`` placeholders.
"""

import json
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QFormLayout

pytestmark = pytest.mark.gui


def _find(window, test_id):
    from gui.agent_tools.ids import find_by_test_id

    widget = find_by_test_id(window, test_id)
    assert widget is not None, f"missing testId {test_id}"
    return widget


def _process_events():
    from PyQt6.QtWidgets import QApplication

    QApplication.processEvents()


def _select_study(window, study_id):
    window.set_investigation("inv_ukf")
    window.set_study(study_id)
    _process_events()


def _protocol(protocol_id, name, type_value, accession, description):
    return {
        "@id": protocol_id,
        "name": name,
        "protocolType": {
            "annotationValue": type_value,
            "termSource": "OBI",
            "termAccession": accession,
        },
        "description": description,
        "parameters": [],
    }


def _process(
    process_id,
    name,
    protocol_name,
    inputs,
    outputs,
    parameter_values,
    performer="",
    date="",
):
    return {
        "@id": process_id,
        "name": name,
        "executesProtocol": {"@id": protocol_name},
        "parameterValues": parameter_values,
        "performer": performer,
        "date": date,
        "inputs": [{"@id": ref} for ref in inputs],
        "outputs": [{"@id": ref} for ref in outputs],
        "comments": [],
    }


def _param(name, annotation_value, unit=None):
    value = {"annotationValue": annotation_value}
    if unit is not None:
        value["unit"] = unit
    return {
        "category": {
            "@id": f"#parameter/{name.replace(' ', '_')}",
            "parameterName": {"annotationValue": name},
        },
        "value": value,
    }


def _micromolar():
    return {
        "annotationValue": "micromolar",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000026",
    }


def _study(study_id, title, source_name, sample_name, process_sequence, assays):
    return {
        "@id": f"#study/{study_id}",
        "filename": f"studies/{study_id}",
        "identifier": study_id,
        "title": title,
        "description": f"Converted study {study_id}",
        "submissionDate": "2026-11-23",
        "publicReleaseDate": "",
        "assays": assays,
        "materials": {
            "sources": [{"@id": "#source/1", "name": source_name, "characteristics": []}],
            "samples": [
                {
                    "@id": "#sample/1",
                    "name": sample_name,
                    "characteristics": [],
                    "derivesFrom": {"@id": "#source/1"},
                    "factorValues": [],
                },
                {
                    "@id": "#sample/2",
                    "name": "Sample_Eylea_2",
                    "characteristics": [],
                    "derivesFrom": {"@id": "#source/1"},
                    "factorValues": [],
                },
            ],
            "otherMaterials": [],
        },
        "protocols": [
            _protocol(
                "#protocol/sample collection",
                "sample collection",
                "sample collection",
                "http://purl.obolibrary.org/obo/OBI_0000659",
                "Collection of samples from source materials",
            ),
            _protocol(
                "#protocol/assay flow cytometry assay",
                "assay flow cytometry assay",
                "assay",
                "http://purl.obolibrary.org/obo/OBI_0000070",
                "Protocol: assay flow cytometry assay",
            ),
        ],
        "processSequence": process_sequence,
        "studyFactors": [],
        "comments": [],
    }


def _facs_assay():
    return {
        "@id": "#assay/assay_E1_facs",
        "name": "Flow cytometry (FACS) analysis - E1",
        "measurementType": {"annotationValue": "flow cytometry assay"},
        "dataFiles": [
            {
                "@id": "#data/facs_file_1",
                "name": "MZ_DAPI_311024_Eylea_mg.fcs",
                "open_me": False,
            }
        ],
        "processSequence": [
            _process(
                "#process/facs_#sample/2",
                "facs_#sample/2",
                "assay flow cytometry assay",
                ["#sample/2"],
                ["#data/facs_file_1"],
                [
                    _param("incubation temperature", "37"),
                    _param("concentration", "2", _micromolar()),
                ],
            )
        ],
    }


def _build_dataset(root: Path) -> Path:
    inv_dir = root / "investigations" / "inv_ukf"

    e1_processes = [
        _process(
            "#process/sample_collection_1",
            "sample_collection_1",
            "sample collection",
            ["#source/1"],
            ["#sample/1", "#sample/2"],
            [],
        ),
        _process(
            "#process/facs_#sample/2",
            "facs_#sample/2",
            "assay flow cytometry assay",
            ["#sample/2"],
            ["#data/facs_file_1"],
            [
                _param("incubation temperature", "37"),
                _param("concentration", "2", _micromolar()),
            ],
            performer="Boneva",
            date="2024-10-31",
        ),
    ]
    e1 = _study(
        "study_E1",
        "E1: FACS analysis on muller_cell",
        "Source_muller_cell",
        "Sample_Positive control_positive",
        e1_processes,
        [_facs_assay()],
    )

    e2_processes = [
        _process(
            "#process/sample_collection_1",
            "sample_collection_1",
            "sample collection",
            ["#source/1"],
            ["#sample/1", "#sample/2"],
            [],
        )
    ]
    e2 = _study(
        "study_E2",
        "E2: nuclear staining on retinal_explant",
        "Source_retinal_explant",
        "Sample_Sorafenib_50",
        e2_processes,
        [],
    )

    for study_id, study in (("study_E1", e1), ("study_E2", e2)):
        study_dir = inv_dir / "studies" / study_id
        study_dir.mkdir(parents=True, exist_ok=True)
        with open(study_dir / "study.json", "w", encoding="utf-8") as f:
            json.dump(study, f, indent=2)

    return inv_dir


@pytest.fixture
def inv_ukf_process_dataset(tmp_path):
    return _build_dataset(tmp_path)


def _facs_item(page):
    for i in range(page.tree.topLevelItemCount()):
        item = page.tree.topLevelItem(i)
        if item.text(0).startswith("FACS"):
            return item
    raise AssertionError("no FACS row in the process tree")


def _parameter_labels(page):
    labels = []
    for row in range(page.params_layout.rowCount()):
        item = page.params_layout.itemAt(row, QFormLayout.ItemRole.LabelRole)
        if item is not None and item.widget() is not None:
            labels.append(item.widget().text())
    return labels


class TestProcessSequenceBareStudyRendering:
    def test_page_loads_and_rows_populate(self, main_window, inv_ukf_process_dataset):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("process_sequence")
        _process_events()

        tree = _find(window, "page.process_sequence.processTree")
        placeholder = _find(window, "page.process_sequence.emptyStateLabel")
        assert tree.topLevelItemCount() == 2
        assert tree.isVisible()
        assert not placeholder.isVisible()

        headers = [tree.headerItem().text(i) for i in range(tree.columnCount())]
        assert headers == ["Process", "Protocol", "Materials"]

        names = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]
        assert "Sample Collection 1" in names
        assert any(name.startswith("FACS (Sample_Eylea_2)") for name in names)

    def test_protocol_renders_from_executesprotocol_at_id(
        self, main_window, inv_ukf_process_dataset
    ):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("process_sequence")
        _process_events()

        page = window.pages["process_sequence"]
        item = _facs_item(page)
        assert item.text(1) == "assay flow cytometry assay"
        assert "OBI_0000070" in item.toolTip(1)
        # The old page hard-coded a "Pending" status into this column.
        assert item.text(1) != "Pending"
        assert "1→1" in item.text(2)
        assert "1f" in item.text(2)

    def test_details_resolve_parameters_inputs_outputs_and_files(
        self, main_window, inv_ukf_process_dataset
    ):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("process_sequence")
        _process_events()

        page = window.pages["process_sequence"]
        page.tree.setCurrentItem(_facs_item(page))
        _process_events()

        assert page.process_name_label.text().startswith("FACS (Sample_Eylea_2)")
        assert "assay flow cytometry assay" in page.protocol_label.text()
        assert "OBI_0000070" in page.protocol_label.text()

        # Parameter values (from the study data, not a template)
        assert page.param_entries["incubation temperature"]["entry"].text() == "37"
        assert page.param_entries["concentration"]["entry"].text() == "2"
        # Unit-aware label: value unit + ontology accession
        labels = _parameter_labels(page)
        assert any("micromolar [UO_0000026]" in label for label in labels)

        # Inputs are sample names, outputs are data-file names -- never
        # "Unknown" and never a raw "#data/..." fragment.
        inputs = [
            page.inputs_list.item(i).text() for i in range(page.inputs_list.count())
        ]
        outputs = [
            page.outputs_list.item(i).text() for i in range(page.outputs_list.count())
        ]
        assert inputs == ["Sample_Eylea_2"]
        assert outputs == ["MZ_DAPI_311024_Eylea_mg.fcs"]

        # Honest, data-derived summary replaces the invented status.
        details = page.details_label.text()
        assert details.startswith("Defined")
        assert "2 parameter(s)" in details
        assert "1 input(s) → 1 output(s)" in details
        assert "1 linked data file(s)" in details
        assert "Performer: Boneva" in details
        assert "Assay: Flow cytometry (FACS) analysis - E1" in details

        # Linked data files surface read-only in the file widget.
        widget = page.file_attachment_widget
        assert "Linked data files" in widget.attachment_sections
        assert "1 file(s) attached" in widget.summary_label.text()

    def test_no_pending_or_unknown_placeholders(
        self, main_window, inv_ukf_process_dataset
    ):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("process_sequence")
        _process_events()

        page = window.pages["process_sequence"]
        tree = page.tree
        for row in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(row)
            cells = [item.text(col) for col in range(tree.columnCount())]
            assert all("Pending" not in cell for cell in cells)
            assert all("Unknown" not in cell for cell in cells)

            page.tree.setCurrentItem(item)
            _process_events()
            assert "Unknown" not in page.process_name_label.text()
            list_texts = [
                page.inputs_list.item(i).text()
                for i in range(page.inputs_list.count())
            ] + [
                page.outputs_list.item(i).text()
                for i in range(page.outputs_list.count())
            ]
            assert all("Unknown" not in text for text in list_texts)
            assert all(not text.startswith("#") for text in list_texts)

    def test_switching_studies_refreshes_the_tree(
        self, main_window, inv_ukf_process_dataset
    ):
        window = main_window
        _select_study(window, "study_E1")
        window._navigate_to_page("process_sequence")
        _process_events()

        page = window.pages["process_sequence"]
        assert page.tree.topLevelItemCount() == 2

        _select_study(window, "study_E2")
        _process_events()
        # E2 has a single collection process; its sample names must replace
        # E1's (no stale rows, no stale details).
        assert page.tree.topLevelItemCount() == 1
        page.tree.setCurrentItem(page.tree.topLevelItem(0))
        _process_events()
        inputs = [
            page.inputs_list.item(i).text() for i in range(page.inputs_list.count())
        ]
        outputs = [
            page.outputs_list.item(i).text() for i in range(page.outputs_list.count())
        ]
        assert inputs == ["Source_retinal_explant"]
        assert "Sample_Sorafenib_50" in outputs
        # E1's sample must not leak into the E2 view.
        assert "Sample_Positive control_positive" not in outputs

        # Switching back repopulates E1's processes.
        _select_study(window, "study_E1")
        _process_events()
        assert page.tree.topLevelItemCount() == 2

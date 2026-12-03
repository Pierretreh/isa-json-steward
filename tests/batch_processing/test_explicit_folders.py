"""Integration tests for explicit-folder conversion (materialized ELN staging).

The ELN GUI flow materializes records and then converts the staged folder
names **explicitly** (no ``--experiment-pattern`` guessing).  These tests
prove that the explicit-folder path finds the same experiments and produces
the same study JSON as the CLI-equivalent pattern run.
"""

import json

import pytest

from gui.eln_import import prepare_eln_archive
from utils.batch.batch_processor import BatchProcessor

pytestmark = pytest.mark.integration


@pytest.fixture
def staged_archive(neutral_profile, neutral_archive, tmp_path):
    """Materialize the committed neutral archive into a temp staging tree."""
    prepared = prepare_eln_archive(neutral_archive, staging_path=tmp_path / "staging")
    return prepared


def _run(staging_root, output_dir, *, folders=None, experiment_pattern=None):
    processor = BatchProcessor(
        investigation_id="inv_parity",
        link_output=False,
        experiment_pattern=experiment_pattern,
        folders=folders,
    )
    return processor.process_batch(
        data_root=str(staging_root),
        output_dir=str(output_dir),
        skip_conversion=True,
        skip_validation=True,
        folders=folders,
    )


def test_explicit_folders_bypass_the_experiment_pattern(staged_archive, tmp_path):
    out = tmp_path / "out_explicit"
    out.mkdir()

    result = _run(staged_archive["staging_root"], out, folders=staged_archive["folders"])

    assert result.total_experiments == 3
    assert sorted(result.selected_folders) == sorted(staged_archive["folders"])
    assert result.errors == []


def test_explicit_folders_match_the_pattern_run(staged_archive, tmp_path):
    out_explicit = tmp_path / "out_explicit"
    out_pattern = tmp_path / "out_pattern"
    out_explicit.mkdir()
    out_pattern.mkdir()

    explicit = _run(staged_archive["staging_root"], out_explicit, folders=staged_archive["folders"])
    pattern = _run(staged_archive["staging_root"], out_pattern, experiment_pattern=r"^ELN\d+")

    assert explicit.total_experiments == pattern.total_experiments == 3
    explicit_studies = sorted((out_explicit / "inv_parity" / "studies").glob("*/study.json"))
    pattern_studies = sorted((out_pattern / "inv_parity" / "studies").glob("*/study.json"))
    assert [path.parent.name for path in explicit_studies] == [
        path.parent.name for path in pattern_studies
    ]
    assert explicit_studies

    for explicit_file, pattern_file in zip(explicit_studies, pattern_studies):
        explicit_payload = json.loads(explicit_file.read_text(encoding="utf-8"))
        pattern_payload = json.loads(pattern_file.read_text(encoding="utf-8"))
        assert explicit_payload == pattern_payload


def test_per_call_folders_override_constructor(staged_archive, tmp_path):
    out = tmp_path / "out_override"
    out.mkdir()

    # Constructor requests all folders; the call narrows to one exact name.
    processor = BatchProcessor(investigation_id="inv_parity", link_output=False)
    result = processor.process_batch(
        data_root=staged_archive["staging_root"],
        output_dir=str(out),
        skip_conversion=True,
        skip_validation=True,
        folders=[staged_archive["folders"][0]],
    )

    assert result.total_experiments == 1
    assert result.selected_folders == [staged_archive["folders"][0]]

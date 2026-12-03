"""
Qt-free configuration snapshot for the batch pipeline worker.

``BatchConfig`` is a plain ``str``/``bool`` dataclass — it deliberately
depends on the standard library only (``dataclasses``) and imports
**no** PyQt6 modules.  This keeps it importable on machines where PyQt6
is unavailable or its native graphics libraries (e.g. ``libEGL.so.1``)
are missing, so the plain-fields contract can be exercised by tests on
every machine.

The Qt-dependent worker (:class:`gui.batch_runner.BatchWorker`) and the
dialog (:class:`gui.dialogs.batch_processing.BatchProcessingDialog`)
import :class:`BatchConfig` from this module (``gui.batch_runner``
re-exports it for backward compatibility).
"""

from dataclasses import dataclass
from typing import List, Optional


@dataclass
class BatchConfig:
    """Main-thread snapshot of everything the worker needs.

    All fields are plain strings/booleans (no profile objects) so they are
    safe to read from a worker thread.
    """

    data_root: str = ""
    output_dir: str = ""
    investigation_id: str = "inv_default"
    #: Optional investigation metadata overrides (same semantics as the CLI
    #: ``--investigation-title`` / ``--investigation-description`` /
    #: ``--partner`` flags).  Empty = the BatchProcessor default
    #: (``"{id} Investigation"`` / ``"Investigation for {id}"`` / no partner
    #: comment), so a blank GUI field stays byte-identical to the CLI.
    investigation_title: str = ""
    investigation_description: str = ""
    investigation_partner: str = ""
    templates_root: str = ""
    reference_investigation: str = ""
    #: Profile schema id for the ELN attachment ledger (resolved on the main
    #: thread; empty = the neutral default).
    attachment_ledger_schema: str = ""
    #: Experiment-folder name pattern override (empty = the profile/default
    #: pattern; the dialog prefills it from the active profile).
    experiment_pattern: str = ""
    #: Optional **explicit** folder names (materialized ELN staging).  When
    #: non-empty the worker bypasses pattern matching and converts exactly
    #: these folders; ``None`` keeps the historical pattern-based scan.
    folders: Optional[List[str]] = None
    skip_conversion: bool = True
    skip_validation: bool = True
    #: Opt-in: write the active profile identity into the generated
    #: investigation JSON (provenance only; never changes study output).
    bind_profile: bool = False
    #: Opt-out: skip registering the output in ``investigations/`` (no
    #: junction/symlink).  Intended for scratch/demo output.
    no_link_output: bool = False
    # Validation layers to run in stage 7 (comma-separated subset of
    # ``schema,semantic,data_file,template,shacl,owl,ols``).  Empty string =
    # the code default: all six core layers, EXCEPT the optional ``ols`` layer.
    validation_layers: str = ""
    # Optional, network-dependent OLS (EBI Ontology Lookup Service) layer.
    # Default OFF; only effective when ``validation_layers`` includes ``ols``
    # (an empty ``validation_layers`` with ``enable_ols=True`` adds ``ols``).
    enable_ols: bool = False

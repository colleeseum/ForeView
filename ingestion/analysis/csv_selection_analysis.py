# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from ingestion.analysis.csv_file_effects import CsvFileEffects


@dataclass(frozen=True, slots=True)
class CsvSelectionAnalysis:
    """Ordered effects with a fingerprint of the committed analysis inputs."""

    state_fingerprint: str
    files: tuple[CsvFileEffects, ...] = field(repr=False)

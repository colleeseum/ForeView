# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field
from typing import TypeAlias

from ingestion.analysis.deposit_statement_file_effects import DepositStatementFileEffects
from ingestion.analysis.transaction_file_effects import TransactionFileEffects

FileEffects: TypeAlias = TransactionFileEffects | DepositStatementFileEffects


@dataclass(frozen=True, slots=True)
class TransactionSelectionAnalysis:
    """Ordered effects with a fingerprint of the committed analysis inputs."""

    state_fingerprint: str
    files: tuple[FileEffects, ...] = field(repr=False)

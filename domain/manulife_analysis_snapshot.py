# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.import_batch import ImportBatch
from domain.investment_holding_evidence import InvestmentHoldingEvidence
from domain.transaction_account_snapshot import TransactionAccountSnapshot


@dataclass(frozen=True, slots=True)
class ManulifeFileRead:
    file_hash: str = field(repr=False)
    filename: str = field(repr=False)
    holding_keys: tuple[tuple[str, str], ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ManulifeAnalysisSnapshot:
    batches: tuple[tuple[str, ImportBatch | None], ...] = field(repr=False)
    selected: TransactionAccountSnapshot | None = field(repr=False)
    holdings: tuple[InvestmentHoldingEvidence, ...] = field(repr=False)
    existing_holding_account_ids: tuple[int, ...]

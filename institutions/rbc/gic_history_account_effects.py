# SPDX-FileCopyrightText: 2026 Mindstep Corporation
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from dataclasses import dataclass, field

from domain.account_ownership import AccountOwnership
from domain.import_batch import ImportBatch
from institutions.rbc.gic_history_account_rules import GicHistoryChildCreation
from institutions.rbc.gic_history_parser import ParsedRbcGicHistory


@dataclass(frozen=True, slots=True)
class GicHistoryAccountEffects:
    """Destination accounts for one file, with any creation and owner-copy proposal.

    A new child is referenced by the index of the file that creates it, including
    on that first file. Copied ownership values retain their source parent IDs.
    """

    document: ParsedRbcGicHistory = field(repr=False)
    parent_account_id: int | None = None
    child_account_id: int | None = None
    child_creation_file_index: int | None = None
    new_child: GicHistoryChildCreation | None = field(default=None, repr=False)
    copied_ownership: tuple[AccountOwnership, ...] = field(default=(), repr=False)
    existing_batch: ImportBatch | None = field(default=None, repr=False)
    repeats_file_index: int | None = None

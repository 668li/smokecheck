"""Cross-layer finding and proof-witness data model (pure stdlib).

Every :class:`CrossLayerFinding` carries a :class:`ProofWitness` so the report
can show *why* a cross-layer rule fired: the schematic evidence, the firmware
evidence, the silicon fact, and (when the 4-state solver ran) a concrete
assignment of the four discrete states.

The module is deliberately dependency-free (Python >= 3.10 standard library
only) so importing ``smokecheck`` never requires ``z3-solver``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(frozen=True)
class ProofWitness:
    """Concrete evidence supporting one cross-layer finding."""

    hw_evidence: str
    fw_evidence: str
    silicon_evidence: str
    # e.g. {"Reset": "...", "Boot": "...", "Active": "...", "Sleep": "..."}
    state_assignment: Dict[str, str] = field(default_factory=dict)
    calculation: str = ''

    def to_dict(self) -> Dict[str, Any]:
        return {
            'hw_evidence': self.hw_evidence,
            'fw_evidence': self.fw_evidence,
            'silicon_evidence': self.silicon_evidence,
            'state_assignment': dict(self.state_assignment),
            'calculation': self.calculation,
        }


@dataclass(frozen=True)
class CrossLayerFinding:
    """One hardware / firmware / silicon cross-layer violation."""

    component_id: str
    pin_name: str
    net_name: str
    rule: str
    severity: str  # 'SMOKE' or 'WARN'
    hw_loc: str
    fw_loc: str
    silicon_fact: str
    formula: str
    message: str
    fix: str
    witness: ProofWitness

    def to_dict(self) -> Dict[str, Any]:
        return {
            'component_id': self.component_id,
            'pin_name': self.pin_name,
            'net_name': self.net_name,
            'rule': self.rule,
            'severity': self.severity,
            'hw_loc': self.hw_loc,
            'fw_loc': self.fw_loc,
            'silicon_fact': self.silicon_fact,
            'formula': self.formula,
            'message': self.message,
            'fix': self.fix,
            'witness': self.witness.to_dict(),
        }


@dataclass
class CoVerifyResult:
    """Aggregate result of a cross-layer co-verification run."""

    findings: List[CrossLayerFinding] = field(default_factory=list)
    incomplete: List[Dict[str, str]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    board_summary: Dict[str, Any] = field(default_factory=dict)
    firmware_summary: Dict[str, Any] = field(default_factory=dict)
    smt_backend: str = 'none'  # 'none' | 'builtin' | 'z3'
    strict: bool = False
    matched_pin_count: int = -1
    inconclusive: bool = False

    @property
    def smoke_count(self) -> int:
        return sum(1 for finding in self.findings if finding.severity == 'SMOKE')

    @property
    def warn_count(self) -> int:
        return sum(1 for finding in self.findings if finding.severity == 'WARN')

    @property
    def exit_code(self) -> int:
        if self.smoke_count > 0:
            return 1
        if self.strict and (self.warn_count > 0 or self.inconclusive):
            return 1
        return 0

    @property
    def passed(self) -> bool:
        return self.status == 'PASS'

    @property
    def status(self) -> str:
        if self.smoke_count > 0 or (self.strict and self.warn_count > 0):
            return 'FAIL'
        if self.inconclusive:
            return 'INCONCLUSIVE'
        return 'PASS'

    def to_dict(self) -> Dict[str, Any]:
        return {
            'status': self.status,
            'passed': self.passed,
            'inconclusive': self.inconclusive,
            'matched_pin_count': self.matched_pin_count,
            'exit_code': self.exit_code,
            'strict': self.strict,
            'smt_backend': self.smt_backend,
            'smoke_count': self.smoke_count,
            'warn_count': self.warn_count,
            'findings': [finding.to_dict() for finding in self.findings],
            'incomplete': [dict(item) for item in self.incomplete],
            'notes': list(self.notes),
            'board_summary': dict(self.board_summary),
            'firmware_summary': dict(self.firmware_summary),
        }


__all__ = ['ProofWitness', 'CrossLayerFinding', 'CoVerifyResult']

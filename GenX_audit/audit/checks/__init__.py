"""Register all audit checks."""

from .data_integrity import DataIntegrityCheck
from .trade_consistency import TradeConsistencyCheck
from .optimization_audit import OptimizationAuditCheck
from .live_audit import LiveAuditCheck
from .ml_audit import MLAuditCheck
from .risk_audit import RiskAuditCheck

CHECKS = {
    'data_integrity': DataIntegrityCheck,
    'trade_consistency': TradeConsistencyCheck,
    'optimization_audit': OptimizationAuditCheck,
    'live_audit': LiveAuditCheck,
    'ml_audit': MLAuditCheck,
    'risk_audit': RiskAuditCheck,
}
class BaseCheck:
    NAME = "Unnamed Check"
    DESCRIPTION = ""

    def __init__(self, loader, config):
        self.loader = loader
        self.config = config
        self.issues = []
        self.stats = {}
        self._logger = lambda _: None

    def set_logger(self, logger):
        self._logger = logger

    def log(self, msg):
        self._logger(msg)

    def run(self):
        raise NotImplementedError
"""Domain models package."""

from hvac_cad.domain.calc_models import (
    BranchAeroResult,
    FanSelectionCandidate,
    NetworkAeroResult,
    RoomActualAirBalance,
    RoomAirExchangeResult,
    SegmentAeroResult,
)
from hvac_cad.domain.catalog_models import (
    DuctCatalogItem,
    FanCatalogItem,
    FittingCatalogItem,
    Manufacturer,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import (
    AirCalcMethod,
    DuctRenderMode,
    FanType,
    FittingKind,
    NodeType,
    RoomType,
    SheetFormat,
    SystemType,
    TerminalKind,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    ProjectMeta,
    Room,
    UnderlayPlan,
    VentSystem,
)

__all__ = [
    "AirCalcMethod",
    "BranchAeroResult",
    "DuctCatalogItem",
    "DuctRenderMode",
    "DuctSegment",
    "FanCatalogItem",
    "FanSelectionCandidate",
    "FanType",
    "FittingCatalogItem",
    "FittingKind",
    "Manufacturer",
    "NetworkAeroResult",
    "NetworkNode",
    "NodeType",
    "ProjectData",
    "ProjectMeta",
    "Room",
    "RoomActualAirBalance",
    "RoomAirExchangeResult",
    "RoomType",
    "SegmentAeroResult",
    "SheetFormat",
    "SystemType",
    "TerminalCatalogItem",
    "TerminalKind",
    "UnderlayPlan",
    "VentSystem",
]

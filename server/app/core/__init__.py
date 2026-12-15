"""
AgentCarDiag Core Engineering Platform Package (Etapas 2 a 8)
Exposes the 11 evolved architectural components:
1. Device Manager (device_manager)
2. Connection Manager (ws_connection_manager, gateway_manager)
3. Session Manager (session_manager)
4. Event Bus (event_bus)
5. Protocol Engine (protocol_engine)
6. Evidence Engine (evidence_engine)
7. Diagnostic Engine (epistemic_diagnostic_engine)
8. Knowledge Engine (knowledge_engine)
9. AI Orchestrator (ai_orchestrator)
10. Health Monitor (health_monitor)
11. Persistent Storage & Flight Recorder (flight_recorder)
"""

from app.core.event_bus import event_bus, EventBus, DiagnosticEvent
from app.core.device_manager import device_manager, safety_guard, DeviceManager, SafetyPolicyGuard
from app.core.protocol_engine import protocol_engine, ProtocolEngine
from app.core.evidence_engine import evidence_engine, EvidenceEngine, EpistemicArtifact
from app.core.knowledge_engine import knowledge_engine, KnowledgeEngine
from app.core.diagnostic_engine import epistemic_diagnostic_engine, EpistemicDiagnosticEngine
from app.core.flight_recorder import flight_recorder, AdaptiveFlightRecorder, TemporalSyncEngine
from app.core.ai_orchestrator import ai_orchestrator, HybridAIOrchestrator, HallucinationGuard
from app.core.health_monitor import health_monitor, session_manager, HealthMonitor, SessionManagerFacade
from app.core.vci_manager import (
    vci_manager,
    VCIManager,
    BaseVCIAdapter,
    DBScarVIIVCIAdapter,
    VLinkerVCIAdapter,
    ESP32ScannerVCIAdapter,
)

__all__ = [
    "event_bus",
    "EventBus",
    "DiagnosticEvent",
    "device_manager",
    "safety_guard",
    "DeviceManager",
    "SafetyPolicyGuard",
    "protocol_engine",
    "ProtocolEngine",
    "evidence_engine",
    "EvidenceEngine",
    "EpistemicArtifact",
    "knowledge_engine",
    "KnowledgeEngine",
    "epistemic_diagnostic_engine",
    "EpistemicDiagnosticEngine",
    "flight_recorder",
    "AdaptiveFlightRecorder",
    "TemporalSyncEngine",
    "ai_orchestrator",
    "HybridAIOrchestrator",
    "HallucinationGuard",
    "health_monitor",
    "session_manager",
    "HealthMonitor",
    "SessionManagerFacade",
    "vci_manager",
    "VCIManager",
    "BaseVCIAdapter",
    "DBScarVIIVCIAdapter",
    "VLinkerVCIAdapter",
    "ESP32ScannerVCIAdapter",
]

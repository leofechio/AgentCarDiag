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

from __future__ import annotations

import importlib
from typing import Any, Dict, Tuple

_LAZY_MAP: Dict[str, Tuple[str, str]] = {
    "event_bus": ("app.core.event_bus", "event_bus"),
    "EventBus": ("app.core.event_bus", "EventBus"),
    "DiagnosticEvent": ("app.core.event_bus", "DiagnosticEvent"),
    "device_manager": ("app.core.device_manager", "device_manager"),
    "safety_guard": ("app.core.device_manager", "safety_guard"),
    "capability_registry": ("app.core.device_manager", "capability_registry"),
    "DeviceManager": ("app.core.device_manager", "DeviceManager"),
    "SafetyPolicyGuard": ("app.core.device_manager", "SafetyPolicyGuard"),
    "HardwareCapabilityRegistry": ("app.core.device_manager", "HardwareCapabilityRegistry"),
    "protocol_engine": ("app.core.protocol_engine", "protocol_engine"),
    "ProtocolEngine": ("app.core.protocol_engine", "ProtocolEngine"),
    "evidence_engine": ("app.core.evidence_engine", "evidence_engine"),
    "EvidenceEngine": ("app.core.evidence_engine", "EvidenceEngine"),
    "EpistemicArtifact": ("app.core.evidence_engine", "EpistemicArtifact"),
    "knowledge_engine": ("app.core.knowledge_engine", "knowledge_engine"),
    "KnowledgeEngine": ("app.core.knowledge_engine", "KnowledgeEngine"),
    "knowledge_core": ("app.core.knowledge_core", "knowledge_core"),
    "AutomotiveKnowledgeCore": ("app.core.knowledge_core", "AutomotiveKnowledgeCore"),
    "epistemic_diagnostic_engine": ("app.core.diagnostic_engine", "epistemic_diagnostic_engine"),
    "EpistemicDiagnosticEngine": ("app.core.diagnostic_engine", "EpistemicDiagnosticEngine"),
    "flight_recorder": ("app.core.flight_recorder", "flight_recorder"),
    "AdaptiveFlightRecorder": ("app.core.flight_recorder", "AdaptiveFlightRecorder"),
    "TemporalSyncEngine": ("app.core.flight_recorder", "TemporalSyncEngine"),
    "ai_orchestrator": ("app.core.ai_orchestrator", "ai_orchestrator"),
    "HybridAIOrchestrator": ("app.core.ai_orchestrator", "HybridAIOrchestrator"),
    "HallucinationGuard": ("app.core.ai_orchestrator", "HallucinationGuard"),
    "health_monitor": ("app.core.health_monitor", "health_monitor"),
    "session_manager": ("app.core.health_monitor", "session_manager"),
    "HealthMonitor": ("app.core.health_monitor", "HealthMonitor"),
    "SessionManagerFacade": ("app.core.health_monitor", "SessionManagerFacade"),
    "comm_session_manager": ("app.core.session_manager", "comm_session_manager"),
    "CommunicationSessionManager": ("app.core.session_manager", "CommunicationSessionManager"),
    "fast_engine": ("app.core.fast_execution", "fast_engine"),
    "FastExecutionEngine": ("app.core.fast_execution", "FastExecutionEngine"),
    "tool_registry": ("app.core.unified_tools", "tool_registry"),
    "UnifiedToolRegistry": ("app.core.unified_tools", "UnifiedToolRegistry"),
    "discovery_engine": ("app.core.discovery_engine", "discovery_engine"),
    "DiscoveryEngine": ("app.core.discovery_engine", "DiscoveryEngine"),
    "self_learning_engine": ("app.core.self_learning", "self_learning_engine"),
    "SelfLearningEngine": ("app.core.self_learning", "SelfLearningEngine"),
    "observability": ("app.core.observability", "observability"),
    "AgentObservabilityTracker": ("app.core.observability", "AgentObservabilityTracker"),
    "vci_manager": ("app.core.vci_manager", "vci_manager"),
    "VCIManager": ("app.core.vci_manager", "VCIManager"),
    "BaseVCIAdapter": ("app.core.vci_manager", "BaseVCIAdapter"),
    "DBScarVIIVCIAdapter": ("app.core.vci_manager", "DBScarVIIVCIAdapter"),
    "VLinkerVCIAdapter": ("app.core.vci_manager", "VLinkerVCIAdapter"),
    "ESP32ScannerVCIAdapter": ("app.core.vci_manager", "ESP32ScannerVCIAdapter"),
}

__all__ = list(_LAZY_MAP.keys())


def __getattr__(name: str) -> Any:
    if name in _LAZY_MAP:
        mod_path, attr_name = _LAZY_MAP[name]
        module = importlib.import_module(mod_path)
        val = getattr(module, attr_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module 'app.core' has no attribute {name!r}")

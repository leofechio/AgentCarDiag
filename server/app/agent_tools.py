import logging
from app.websocket_manager import gateway_manager
from app.core.unified_tools import tool_registry

logger = logging.getLogger("cardiag.tools")


async def read_obd_live_data(pid: str) -> dict:
    """
    Requisita ativamente um valor do veículo através do ESP32 ou da VCI ativa no VCIManager.
    Espera a resposta real chegar antes de retornar à IA.
    """
    logger.info(f"[Agent Tools] IA requisitou leitura ao vivo do PID: {pid}")

    # 1. Tenta via ESP32 Gateway se conectado
    sc = gateway_manager.nodes.get("Scanner_CAN") or gateway_manager.nodes.get("scanner")
    if sc and sc.get("ws"):
        try:
            response = await gateway_manager.request_pid_from_esp32(pid, timeout=5.0)
            if response and "parsed_value" in response:
                return {
                    "status": "success",
                    "pid": pid,
                    "value": response["parsed_value"],
                    "raw_hex": response.get("raw", ""),
                }
        except Exception as e:
            logger.warning(f"[Agent Tools] Falha ESP32 para PID {pid}: {e}")

    # 2. Fallback unificado via UnifiedToolRegistry / VCIManager (DBScar VII / vLinker)
    res = await tool_registry.invoke("ecu_read_pid", {"pid": pid})
    if res.get("ok"):
        decoded = res.get("decoded", {})
        return {
            "status": "success",
            "pid": pid,
            "value": decoded.get("value"),
            "unit": decoded.get("unit", ""),
            "adapter_id": res.get("adapter_id"),
        }
    return {"status": "error", "message": res.get("error", "Hardware inalcançável ou resposta vazia.")}


__all__ = ["read_obd_live_data", "tool_registry"]

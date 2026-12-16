import os
import json
import logging
import urllib.request
import urllib.error
import asyncio

# Tenta ler o .env diretamente se não estiver no os.environ
env_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
if os.path.exists(env_path):
    with open(env_path, "r") as f:
        for line in f:
            if "=" in line and not line.startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ[k.strip()] = v.strip().strip('"\'')

from app.agent_tools import read_obd_live_data, tool_registry

logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent"

SYSTEM_INSTRUCTION = (
    "Você é o Agente Diagnosta Automotivo Sênior do AgentCarDiag. "
    "Sua função é cruzar dados digitais e anomalias físicas para encontrar o defeito. "
    "Você possui acesso unificado às ferramentas de Veículo, ECU, Protocolo, VCI, Conhecimento, Evidências e Osciloscópio. "
    "Regras: "
    "1. Consulte resolve_vehicle e knowledge_search_all/knowledge_correlate antes de pedir leituras repetidas. "
    "2. Se a defasagem de dentes (tooth_offset) for > 0, é problema de sincronismo mecânico. "
    "3. Se suspeitar de mistura rica/pobre, leia os PIDs de Fuel Trim (0106/0107/0114). "
    "4. Só dê a resposta final quando tiver certeza. A resposta final DEVE ser em JSON com as chaves: "
    "'veredicto_principal' (string), 'certeza_pct' (int), 'passos_oficina' (lista de strings). NUNCA DEVOLVA TEXTO PURO NA RESPOSTA FINAL."
)

TOOL_DECLARATION = tool_registry.to_gemini_function_declarations()


async def _make_async_request(url, data_bytes):
    """Executa a chamada web de forma assíncrona para não travar o FastAPI."""
    loop = asyncio.get_running_loop()
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    def _do_req():
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            return resp.read().decode("utf-8")

    return await loop.run_in_executor(None, _do_req)


async def query_gemini_diagnostician(oem_data: dict, inconsistencies: list, live_summary: dict) -> dict:
    api_key = os.getenv("GEMINI_API_KEY", GEMINI_API_KEY).strip()
    if not api_key:
        return {
            "veredicto_principal": "Chave GEMINI_API_KEY não configurada no servidor (.env).",
            "certeza_pct": 0,
            "passos_oficina": ["Configure a GEMINI_API_KEY no arquivo .env para ativar a IA em nuvem."],
            "llm_metrics": {"llm_calls": 0, "prompt_tokens": 0, "output_tokens": 0},
        }

    url = f"{GEMINI_ENDPOINT}?key={api_key}"
    prompt_payload = {
        "montadora": oem_data.get("name", "Genérico"),
        "inconsistencias_detectadas": inconsistencies,
        "telemetria": live_summary
    }
    history = [
        {
            "role": "user",
            "parts": [{"text": f"Contexto do veículo e anomalias:\n{json.dumps(prompt_payload, ensure_ascii=False)}"}]
        }
    ]

    max_turns = 5
    turn = 0
    total_prompt_tokens = None
    total_output_tokens = None

    while turn < max_turns:
        turn += 1
        body = {
            "contents": history,
            "systemInstruction": {"parts": [{"text": SYSTEM_INSTRUCTION}]},
            "tools": [tool_registry.to_gemini_function_declarations()],
            "generationConfig": {"temperature": 0.2, "topP": 0.8}
        }

        try:
            data_bytes = json.dumps(body).encode("utf-8")
            raw_response = await _make_async_request(url, data_bytes)
            data = json.loads(raw_response)

            usage = data.get("usageMetadata")
            if isinstance(usage, dict) and ("promptTokenCount" in usage or "candidatesTokenCount" in usage):
                p_tok = usage.get("promptTokenCount")
                o_tok = usage.get("candidatesTokenCount")
                total_prompt_tokens = (total_prompt_tokens or 0) + int(p_tok or 0)
                total_output_tokens = (total_output_tokens or 0) + int(o_tok or 0)
                from app.core.observability import observability
                observability.record_llm_usage("default", 1, int(p_tok) if p_tok is not None else None, int(o_tok) if o_tok is not None else None)
            else:
                from app.core.observability import observability
                observability.record_llm_usage("default", 1, None, None)

            candidate = data.get("candidates", [{}])[0]
            content = candidate.get("content", {})
            parts = content.get("parts", [])
            if not parts:
                break

            function_call = next((p["functionCall"] for p in parts if "functionCall" in p), None)
            if function_call:
                history.append(content)
                name = function_call.get("name", "")
                args = function_call.get("args", {}) or {}
                logger.info(f"[IA LOOP] Model requested {name} with args {args}")

                if name == "read_obd_live_data" and "pid" in args:
                    func_result = await read_obd_live_data(args["pid"])
                else:
                    func_result = await tool_registry.invoke(name, args)

                history.append({
                    "role": "function",
                    "parts": [{
                        "functionResponse": {
                            "name": name,
                            "response": func_result
                        }
                    }]
                })
                continue

            raw_text = parts[0].get("text", "")
            clean_text = raw_text.replace("```json\n", "").replace("```", "").strip()
            metrics = {
                "llm_calls": turn,
                "prompt_tokens": total_prompt_tokens,
                "output_tokens": total_output_tokens,
            }
            try:
                final_json = json.loads(clean_text)
                if isinstance(final_json, dict):
                    final_json["llm_metrics"] = metrics
                return final_json
            except json.JSONDecodeError:
                return {
                    "veredicto_principal": "A IA não retornou um JSON válido.",
                    "certeza_pct": 50,
                    "passos_oficina": ["Tente novamente.", f"Saída bruta: {clean_text}"],
                    "llm_metrics": metrics,
                }

        except urllib.error.HTTPError as e:
            err_msg = e.read().decode("utf-8", errors="ignore")
            logger.error(f"Erro HTTP Gemini API ({e.code}): {err_msg}")
            return {
                "veredicto_principal": f"Erro na API do Gemini ({e.code}).",
                "certeza_pct": 0,
                "passos_oficina": [f"Detalhe: {err_msg[:120]}"]
            }
        except Exception as e:
            logger.exception("Falha na requisição Gemini")
            return {
                "veredicto_principal": f"Falha na requisição da IA: {str(e)}",
                "certeza_pct": 0,
                "passos_oficina": ["Verifique a conexão com a internet e logs do container."]
            }
            
    return {
        "veredicto_principal": "A IA excedeu o número máximo de turnos de investigação.",
        "certeza_pct": 0,
        "passos_oficina": ["O problema é complexo demais para resolução automática."]
    }

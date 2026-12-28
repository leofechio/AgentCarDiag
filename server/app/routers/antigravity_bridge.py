"""
antigravity_bridge.py — Ponte Remota Mobile para o Antigravity
Permite ao admin acessar pelo celular em diag.anality.me/chat:
- Visualizar o histórico e ações do Antigravity em tempo real
- Enviar mensagens e comandos para o assistente
- Enviar prints/fotos do celular
"""

import os
import re
import json
import uuid
import base64
import logging
from pathlib import Path
from datetime import datetime, timezone
import urllib.request
import urllib.error
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, status, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional, List

logger = logging.getLogger("cardiag.remote_chat")

router = APIRouter(tags=["Antigravity Remote Bridge"])

def _resolve_active_brain_dir() -> Path:
    brain_root = Path.home() / ".gemini" / "antigravity" / "brain"
    if brain_root.exists():
        candidates = list(brain_root.glob("*/.system_generated/logs/transcript.jsonl"))
        if candidates:
            newest = max(candidates, key=lambda p: p.stat().st_mtime)
            return newest.parent.parent.parent
    fallback = Path(__file__).resolve().parents[3] / "workshop_data" / "remote_chat"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


BRAIN_CONV_DIR = _resolve_active_brain_dir()
TRANSCRIPT_PATH = BRAIN_CONV_DIR / ".system_generated" / "logs" / "transcript.jsonl"
if not TRANSCRIPT_PATH.parent.exists():
    TRANSCRIPT_PATH = BRAIN_CONV_DIR / "transcript.jsonl"
UPLOAD_DIR = BRAIN_CONV_DIR / ".user_uploaded"
try:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

PREFERRED_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
]


@router.get("/api/remote/transcript")
async def get_remote_transcript():
    """Lê o histórico do Antigravity para exibir na interface mobile."""
    if not TRANSCRIPT_PATH.exists():
        return {"messages": []}

    messages = []
    try:
        with open(TRANSCRIPT_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    source = entry.get("source")
                    step_type = entry.get("type")
                    content = entry.get("content", "")
                    created_at = entry.get("created_at", "")

                    # 1. Mensagem do Usuário
                    if step_type == "USER_INPUT" or source == "USER_EXPLICIT":
                        if "<USER_REQUEST>" in content:
                            m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", content, re.DOTALL)
                            clean_text = m.group(1).strip() if m else content
                        else:
                            clean_text = content.strip()

                        # Detecta se há imagens anexadas
                        image_urls = []
                        if ".user_uploaded" in content:
                            for img_match in re.finditer(r"/\S+/\.user_uploaded/(\S+)", content):
                                fn = img_match.group(1).rstrip("),.;\"'")
                                image_urls.append(f"/api/remote/image/{fn}")

                        messages.append({
                            "role": "user",
                            "content": clean_text,
                            "image": image_urls[0] if image_urls else None,
                            "images": image_urls,
                            "time": created_at
                        })

                    # 2. Resposta do Assistente
                    elif source == "MODEL" and step_type == "PLANNER_RESPONSE" and content:
                        messages.append({
                            "role": "assistant",
                            "content": content,
                            "time": created_at
                        })
                except Exception:
                    continue
    except Exception as e:
        logger.error(f"Erro ao ler transcript: {e}")

    return {"messages": messages[-40:]}


@router.get("/api/remote/image/{filename}")
async def get_uploaded_image(filename: str):
    """Serve imagens enviadas para exibição no chat."""
    from fastapi.responses import FileResponse
    file_path = UPLOAD_DIR / filename
    if file_path.exists() and file_path.is_file():
        return FileResponse(file_path)
    raise HTTPException(status_code=404, detail="Imagem não encontrada")


class MobileMessagePayload(BaseModel):
    message: str
    image_url: Optional[str] = None
    image_urls: Optional[List[str]] = []


@router.post("/api/remote/send")
async def send_mobile_message(payload: MobileMessagePayload):
    """
    Recebe mensagem do celular e executa com fallback inteligente de modelos.
    Garante resposta imediata no celular e espelha no log do servidor.
    Suporta múltiplos prints e imagens anexadas de uma só vez.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY não configurada no servidor.")

    history = []
    try:
        if TRANSCRIPT_PATH.exists():
            with open(TRANSCRIPT_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    entry = json.loads(line.strip())
                    st = entry.get("type")
                    src = entry.get("source")
                    ct = entry.get("content", "")
                    if (st == "USER_INPUT" or src == "USER_EXPLICIT") and ct:
                        if "<USER_REQUEST>" in ct:
                            m = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", ct, re.DOTALL)
                            clean = m.group(1).strip() if m else ct
                        else:
                            clean = ct.strip()
                        history.append({"role": "user", "parts": [{"text": clean}]})
                    elif src == "MODEL" and st == "PLANNER_RESPONSE" and ct:
                        history.append({"role": "model", "parts": [{"text": ct}]})
    except Exception:
        pass

    history = history[-6:]
    user_parts = []
    if payload.message and payload.message.strip():
        user_parts.append({"text": payload.message.strip()})
    else:
        user_parts.append({"text": "Analise as imagens anexadas e forneça diagnóstico técnico."})

    # Coleta todas as imagens anexadas
    all_images = []
    if payload.image_urls:
        for u in payload.image_urls:
            if u and u not in all_images:
                all_images.append(u)
    if payload.image_url and payload.image_url not in all_images:
        all_images.append(payload.image_url)

    for img_url in all_images:
        if "/api/remote/image/" in img_url:
            fname = img_url.split("/")[-1]
            img_path = UPLOAD_DIR / fname
            if img_path.exists():
                try:
                    mime = "image/png"
                    if fname.lower().endswith((".jpg", ".jpeg")):
                        mime = "image/jpeg"
                    elif fname.lower().endswith(".webp"):
                        mime = "image/webp"
                    b64 = base64.b64encode(img_path.read_bytes()).decode("utf-8")
                    user_parts.append({
                        "inlineData": {
                            "mimeType": mime,
                            "data": b64
                        }
                    })
                except Exception as e:
                    logger.error(f"Erro ao embutir imagem {fname}: {e}")

    history.append({"role": "user", "parts": user_parts})

    system_instruction = (
        "Você é o Antigravity, o Engenheiro Automotivo Chefe e Diagnosticador Pericial do projeto AgentCarDiag. "
        "Você opera de forma AUTÔNOMA pelo portal remoto diag.anality.me/chat, exatamente como na IDE.\n"
        "MENTALIDADE AUTÔNOMA DE DIAGNÓSTICO:\n"
        "1. Quando o usuário citar um veículo (marca/modelo/ano/VIN), chame PRIMEIRO `resolve_vehicle_protocol` para obter "
        "os protocolos prioritários, IDs CAN ou endereços K-Line e limitações físicas do vLinker MC+.\n"
        "2. Se o usuário perguntar o que aconteceu em leituras anteriores ou se algo falhou, chame `get_recent_evidence_logs` "
        "para inspecionar os JSONs reais de evidência antes de responder.\n"
        "3. NUNCA pare na primeira falha (`BUS INIT: ERROR`, `NO DATA`, `7F ...`) nem peça ao usuário para fazer algo que você mesmo pode testar:\n"
        "   - Em K-Line pré-EOBD (ex: Mercedes W202 1998, VAG pré-2001, BMW E46): carros pré-2001 frequentemente NÃO respondem a `01 00` genérico! "
        "Tente em sequência: `ATSP5` (Fast Init) com `ATSH 81 12 F1` + `81` (StartCommunication), `ATSH 81 10 F1` + `81`, `ATSH C1 33 F1` + `81`, "
        "`ATSP4` (KWP 5-Baud) com `ATIIA 12` / `ATIIA 10`, e `ATSP3` (ISO 9141-2). Nunca envie comandos CAN (`ATSH 7E0`/`ATCRA`) em K-Line.\n"
        "   - Em CAN: tente `ATSP6` (11b 500k), `ATSP7` (29b 500k), `ATSP8` (11b 250k) com `ATSH 7E0` + `ATCRA 7E8` + `10 03` + `19 02 FF`.\n"
        "4. Pinagem correta (NÃO confunda):\n"
        "   - Conector redondo Mercedes 38 pinos (W202/W210/Sprinter): Pino 1=GND, Pinos 2/3=+12V, **Pino 4=K-Line do Motor** (NÃO é GND!).\n"
        "   - Conector OBD-II 16 pinos: Pinos 4/5=GND, Pino 7=K-Line (único pino K-Line nativo do vLinker MC+), Pinos 6/14=CAN, Pino 16=+12V.\n"
        "5. REGRAS ESTRITAS (ZERO ALUCINAÇÃO E EXECUÇÃO COMPLETA):\n"
        "   - NUNCA responda 'Vou verificar', 'Estou iniciando', 'Aguarde' ou 'Em andamento' sem executar as ferramentas na mesma hora!\n"
        "   - Execute TODAS as chamadas de ferramenta necessárias em sequência até concluir o objetivo (handshake, leitura, análise, PDF) e entregue o resultado final completo de uma vez.\n"
        "   - NUNCA invente leituras, DTCs, resets ou PDFs. Sempre use `get_vlinker_status` / `run_vlinker_commands` / `generate_pdf_report`.\n"
        "   - Se `init_adapter=True` no `run_vlinker_commands`, NÃO inclua `ATZ` dentro de `commands`.\n"
        "   - Se todas as tentativas físicas no carro falharem, explique o motivo técnico real com base nos logs observados (ex: protocolo proprietário pré-EOBD fora do alcance do ELM327/vLinker, recomendando Launch DBScar VII se aplicável)."
    )

    tools_decl = [{
        "functionDeclarations": [
            {
                "name": "resolve_vehicle_protocol",
                "description": "Consulta o ProtocolEngine do AgentCarDiag para descobrir barramento, prioridade de protocolos (CAN vs K-Line), endereços de módulos e limitações do vLinker MC+ para o veículo.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "vehicle_text": {"type": "STRING", "description": "Descrição do veículo (ex: 'Mercedes C180 1998', 'VW Golf 2016')"},
                        "brand": {"type": "STRING", "description": "Montadora opcional"},
                        "year": {"type": "INTEGER", "description": "Ano opcional"},
                        "vin": {"type": "STRING", "description": "VIN opcional"}
                    },
                    "required": ["vehicle_text"]
                }
            },
            {
                "name": "get_vlinker_status",
                "description": "Verifica se o celular Android está conectado na ponte WebSocket (/ws/vlinker-phone) e se o BLE do vLinker MC+ está pronto.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "device_id": {"type": "STRING", "description": "ID do adaptador (padrão: default_vlinker)"}
                    }
                }
            },
            {
                "name": "get_recent_evidence_logs",
                "description": "Lê os últimos registros JSON reais de evidências (comandos enviados, respostas brutas, latência BLE e erros) para diagnosticar o que aconteceu em leituras anteriores.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "limit": {"type": "INTEGER", "description": "Quantidade de arquivos recentes (padrão: 5, máx: 10)"}
                    }
                }
            },
            {
                "name": "run_vlinker_commands",
                "description": "Executa comandos AT/OBD-II/UDS/KWP reais no veículo através da ponte Bluetooth do celular conectado e grava registro de evidências.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "commands": {
                            "type": "ARRAY",
                            "items": {"type": "STRING"},
                            "description": "Lista de comandos AT ou hexadecimais OBD/UDS/KWP (NÃO inclua ATZ se init_adapter=True)"
                        },
                        "device_id": {"type": "STRING", "description": "ID do adaptador (padrão: default_vlinker)"},
                        "protocol": {"type": "STRING", "description": "Protocolo ATSP opcional ('0'=Auto, '3'=ISO9141, '4'=KWP 5-Baud, '5'=KWP Fast, '6'=CAN 11b 500k, '7'=CAN 29b)"},
                        "init_adapter": {"type": "BOOLEAN", "description": "Se true (padrão), executa ATZ/ATE0/ATL0/ATS1/ATH1/ATAL antes dos comandos"}
                    },
                    "required": ["commands"]
                }
            },
            {
                "name": "generate_pdf_report",
                "description": "Gera um arquivo PDF real com o laudo técnico do veículo e disponibiliza na aba Ver Laudos PDF.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "vehicle": {"type": "STRING", "description": "Identificação do veículo (ex: Mercedes C180)"},
                        "summary": {"type": "STRING", "description": "Resumo técnico baseado apenas nos dados reais observados"},
                        "findings": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Lista de achados/leituras reais"},
                        "recommendations": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Lista de recomendações técnicas"},
                        "filename_prefix": {"type": "STRING", "description": "Prefixo do arquivo PDF (ex: c180_laudo)"}
                    },
                    "required": ["vehicle", "summary"]
                }
            }
        ]
    }]

    async def _exec_tool(name: str, args: dict) -> dict:
        from app.routers.vlinker_bridge import bridge_manager
        if name == "resolve_vehicle_protocol":
            try:
                from app.core.protocol_engine import ProtocolEngine
                plan = ProtocolEngine.resolve_vehicle_diagnostic_plan(
                    vehicle_text=str(args.get("vehicle_text") or ""),
                    brand=str(args.get("brand") or ""),
                    year=args.get("year"),
                    vin=str(args.get("vin") or ""),
                )
                vlim = ProtocolEngine.check_vlinker_limitations(plan)
                return {"ok": True, "plan": plan, "vlinker_limitations": vlim}
            except Exception as e:
                return {"ok": False, "error": str(e)}

        if name == "get_recent_evidence_logs":
            lim = max(1, min(10, int(args.get("limit") or 5)))
            ev_dir = Path(__file__).resolve().parents[2] / "data" / "evidence_logs"
            if not ev_dir.exists():
                return {"ok": True, "logs": []}
            files = sorted(ev_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:lim]
            logs = []
            for fp in files:
                try:
                    logs.append({"file": fp.name, "data": json.loads(fp.read_text(encoding="utf-8"))})
                except Exception:
                    continue
            return {"ok": True, "logs": logs}

        if name == "get_vlinker_status":
            dev = str(args.get("device_id") or "default_vlinker")
            snap = bridge_manager.status_snapshot()
            return {"ok": True, "device_id": dev, "status": snap.get(dev, {"phone_connected": False, "ble_state": "disconnected"})}

        if name == "run_vlinker_commands":
            dev = str(args.get("device_id") or "default_vlinker")
            proto = str(args.get("protocol") or "0")
            init_ad = bool(args.get("init_adapter", True))
            raw_cmds = [str(c).strip() for c in (args.get("commands") or []) if str(c).strip()]
            if init_ad:
                redundant = {"ATZ", "ATE0", "ATL0", "ATS1", "ATH1", "ATAL"}
                raw_cmds = [c for c in raw_cmds if c.upper().replace(" ", "") not in redundant]
            cmds = raw_cmds[:15]
            st = bridge_manager.get_or_create(dev)
            if st.phone_ws is None:
                return {"ok": False, "error": "PHONE_OFFLINE", "detail": "Celular não conectado na aba Ponte BLE."}
            if st.needs_recovery:
                return {"ok": False, "error": "ADAPTER_NEEDS_RECOVERY", "detail": "Adaptador aguardando confirmação de recuperação."}
            if st.ble_state not in ("ready", "idle"):
                return {"ok": False, "error": f"BLE_NOT_READY:{st.ble_state}", "detail": f"Estado BLE atual: {st.ble_state}"}

            seq = []
            if init_ad:
                seq.extend(["ATZ", "ATE0", "ATL0", "ATS1", "ATH1", "ATAL"])
            if proto and proto != "0":
                seq.append(f"ATSP{proto}")
            seq.extend(cmds)

            results = []
            for idx, c in enumerate(seq):
                req_id = f"chat-{uuid.uuid4().hex[:10]}"
                r = await bridge_manager.execute_command(st, req_id, c, timeout_ms=5500)
                raw_clean = str(r.get("raw", "")).replace("\r", "\n").replace(">", "").strip()
                results.append({
                    "command": c,
                    "response": raw_clean,
                    "ble_ms": r.get("ble_ms", 0.0),
                    "error": r.get("error"),
                })

            ev_dir = Path(__file__).resolve().parents[2] / "data" / "evidence_logs"
            try:
                ev_dir.mkdir(parents=True, exist_ok=True)
                ev_file = ev_dir / f"remote_chat_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                ev_file.write_text(json.dumps({"device_id": dev, "records": results}, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return {"ok": True, "device_id": dev, "results": results}

        if name == "generate_pdf_report":
            vehicle = str(args.get("vehicle") or "Veiculo")
            summary = str(args.get("summary") or "")
            findings = [str(x) for x in (args.get("findings") or [])]
            recs = [str(x) for x in (args.get("recommendations") or [])]
            prefix = re.sub(r"[^A-Za-z0-9_-]", "_", str(args.get("filename_prefix") or "laudo"))[:32]
            fname = f"{prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
            out_dir = Path(__file__).resolve().parents[2] / "data" / "reports"
            out_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = out_dir / fname
            lines = [
                f"AgentCarDiag - Informe Tecnico Pericial",
                f"Fecha: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"Vehiculo: {vehicle}",
                "-" * 72,
                "Resumen:",
                *([summary[i:i+85] for i in range(0, len(summary), 85)] if summary else ["Sin resumen."]),
                "-" * 72,
                "Lecturas / Hallazgos:",
                *(findings or ["Sin lecturas registradas."]),
                "-" * 72,
                "Recomendaciones:",
                *(recs or ["Revisar en taller."]),
            ]
            _write_simple_pdf(pdf_path, lines)
            return {
                "ok": True,
                "filename": fname,
                "download_url": f"/api/remote/reports/{fname}",
                "note": "PDF real gerado e disponível na aba Ver Laudos PDF.",
            }
        return {"ok": False, "error": f"Ferramenta desconhecida: {name}"}

    loop = asyncio.get_running_loop()
    reply = None
    last_err = None

    for model_name in PREFERRED_MODELS:
        conv = list(history)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        try:
            for _turn in range(8):
                body = {
                    "contents": conv,
                    "systemInstruction": {"parts": [{"text": system_instruction}]},
                    "tools": tools_decl,
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                raw = await loop.run_in_executor(None, lambda r=req: urllib.request.urlopen(r, timeout=20).read().decode())
                res = json.loads(raw)
                cand = (res.get("candidates") or [{}])[0]
                content = cand.get("content") or {}
                parts = content.get("parts") or []
                if not parts:
                    break

                fn_call = next((p["functionCall"] for p in parts if "functionCall" in p), None)
                if fn_call:
                    conv.append(content)
                    fn_name = fn_call.get("name", "")
                    fn_args = fn_call.get("args") or {}
                    tool_res = await _exec_tool(fn_name, fn_args)
                    conv.append({
                        "role": "user",
                        "parts": [{
                            "functionResponse": {
                                "name": fn_name,
                                "response": tool_res,
                            }
                        }],
                    })
                    continue

                text_parts = [p["text"] for p in parts if "text" in p]
                if text_parts:
                    reply = "\n".join(text_parts)
                break
            if reply:
                break
        except Exception as e:
            last_err = e
            continue

    if not reply:
        return {"status": "error", "reply": f"Serviço temporariamente ocupado nos modelos Google. Erro: {last_err}"}

    # Registra no transcript para sincronizar
    now_iso = datetime.now(timezone.utc).isoformat()
    imgs_annot = " ".join([str(UPLOAD_DIR / u.split("/")[-1]) for u in all_images])
    prompt_record = f"<USER_REQUEST>[Celular] {payload.message} {imgs_annot}".strip() + "</USER_REQUEST>"

    try:
        with open(TRANSCRIPT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "status": "DONE",
                "created_at": now_iso,
                "content": prompt_record
            }) + "\n")
            f.write(json.dumps({
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": now_iso,
                "content": reply
            }) + "\n")
    except Exception:
        pass

    return {"status": "ok", "reply": reply}


@router.post("/api/remote/upload")
async def upload_mobile_image(file: UploadFile = File(...)):
    """Recebe um print ou foto do celular e salva para uso imediato no chat."""
    ext = Path(file.filename or "print.png").suffix or ".png"
    unique_name = f"mobile_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{ext}"
    dest = UPLOAD_DIR / unique_name

    content = await file.read()
    with open(dest, "wb") as f:
        f.write(content)

    return {
        "status": "ok",
        "filename": unique_name,
        "url": f"/api/remote/image/{unique_name}"
    }


@router.post("/api/remote/upload-multi")
async def upload_multi_mobile_images(files: List[UploadFile] = File(...)):
    """Recebe múltiplos prints/fotos do celular simultaneamente em lote."""
    results = []
    for file in files:
        ext = Path(file.filename or "print.png").suffix or ".png"
        unique_name = f"mobile_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{ext}"
        dest = UPLOAD_DIR / unique_name
        content = await file.read()
        with open(dest, "wb") as f:
            f.write(content)
        results.append({
            "original_name": file.filename or unique_name,
            "filename": unique_name,
            "url": f"/api/remote/image/{unique_name}"
        })
    return {"status": "ok", "files": results}


def _authorize_report_access(request_token: Optional[str], auth_header: str) -> bool:
    import secrets
    from app.config import WS_TOKEN
    tok = (request_token or "").strip()
    if not tok and auth_header.lower().startswith("bearer "):
        tok = auth_header[7:].strip()
    return bool(tok and WS_TOKEN and secrets.compare_digest(tok, WS_TOKEN))


def _write_simple_pdf(pdf_path: Path, lines: List[str]) -> None:
    """Gera um PDF A4 válido em Python puro (sem dependências externas no container)."""
    def _esc(s: str) -> str:
        s_ascii = s.encode("latin-1", errors="replace").decode("latin-1")
        return s_ascii.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream_cmds = ["BT", "/F1 10 Tf", "40 800 Td", "14 TL"]
    for idx, line in enumerate(lines[:52]):
        if idx == 0:
            stream_cmds.append(f"({_esc(line)}) Tj")
        else:
            stream_cmds.append(f"T* ({_esc(line)}) Tj")
    stream_cmds.append("ET")
    stream_bytes = "\n".join(stream_cmds).encode("latin-1")

    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("ascii") + stream_bytes + b"\nendstream endobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    pdf_path.write_bytes(bytes(buf))


def _reports_dirs() -> List[Path]:
    dirs = [
        Path(__file__).resolve().parents[2] / "data" / "reports",
        Path.home() / "Desktop" / "informa",
        Path.home() / "Área de Trabalho" / "informa",
        Path(__file__).resolve().parents[3] / "workshop_data" / "reports",
    ]
    return [d for d in dirs if d.exists() and d.is_dir()]


@router.get("/chat", response_class=HTMLResponse)
async def serve_remote_chat():
    """Serve a interface mobile remote_chat.html em /chat."""
    from app.config import STATIC_DIR
    chat_file = STATIC_DIR / "remote_chat.html"
    if chat_file.exists():
        return HTMLResponse(chat_file.read_text(encoding="utf-8"))
    raise HTTPException(status_code=404, detail="remote_chat.html não encontrado")


@router.get("/api/remote/reports")
async def list_remote_reports(request: Request, token: Optional[str] = None):
    """Lista os últimos laudos em PDF disponíveis para download/compartilhamento no celular."""
    if token and not _authorize_report_access(token, ""):
        raise HTTPException(status_code=401, detail="Token inválido")
    items = []
    seen = set()
    for d in _reports_dirs():
        for pdf in sorted(d.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            if pdf.name in seen:
                continue
            seen.add(pdf.name)
            st = pdf.stat()
            items.append({
                "filename": pdf.name,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                "download_url": f"/api/remote/reports/{pdf.name}",
            })
    items = items[:20]

    accept = request.headers.get("accept", "")
    if "text/html" in accept:
        rows = "".join(
            f'<div style="background:#1e293b;padding:12px;border-radius:8px;margin-bottom:10px;">'
            f'<div style="color:#f8fafc;font-weight:bold;word-break:break-all;">{it["filename"]}</div>'
            f'<div style="color:#94a3b8;font-size:12px;margin:4px 0;">{round(it["size_bytes"]/1024, 1)} KB</div>'
            f'<a href="{it["download_url"]}" style="display:inline-block;background:#0ea5e9;color:#0f172a;'
            f'padding:8px 14px;border-radius:6px;text-decoration:none;font-weight:bold;">Baixar / Abrir PDF</a>'
            f'</div>'
            for it in items
        ) or '<p style="color:#94a3b8;">Nenhum laudo PDF encontrado ainda.</p>'
        html = (
            '<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Laudos PDF</title></head>'
            '<body style="background:#0f172a;color:#f8fafc;font-family:sans-serif;padding:16px;">'
            '<h3 style="margin-top:0;">Laudos Periciais em PDF</h3>'
            f'{rows}</body></html>'
        )
        return HTMLResponse(html)

    return {"reports": items}


@router.get("/api/remote/reports/{filename}")
async def download_remote_report(filename: str):
    """Baixa um PDF específico de laudo para abrir/compartilhar no celular."""
    from fastapi.responses import FileResponse
    safe_name = Path(filename).name
    if not safe_name.lower().endswith(".pdf") or safe_name != filename:
        raise HTTPException(status_code=400, detail="Nome de PDF inválido")
    for d in _reports_dirs():
        candidate = d / safe_name
        if candidate.exists() and candidate.is_file():
            return FileResponse(
                path=str(candidate),
                media_type="application/pdf",
                filename=safe_name,
            )
    raise HTTPException(status_code=404, detail="Relatório PDF não encontrado")



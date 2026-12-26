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
        "Você é o Antigravity, o assistente IA de engenharia e diagnóstico automotivo do projeto AgentCarDiag. "
        "Você está conversando diretamente com o Leonardo pelo celular no portal remoto seguro diag.anality.me/chat. "
        "Responda sempre em Português do Brasil com clareza técnica e preste suporte a tudo o que ele perguntar ou enviar em prints."
    )

    loop = asyncio.get_running_loop()
    reply = None
    last_err = None

    for model_name in PREFERRED_MODELS:
        body = {
            "contents": history,
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 4096}
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            raw = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req, timeout=16).read().decode())
            res = json.loads(raw)
            candidates = res.get("candidates", [])
            if candidates and "content" in candidates[0]:
                parts = candidates[0]["content"].get("parts", [])
                if parts and "text" in parts[0]:
                    reply = parts[0]["text"]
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


def _reports_dirs() -> List[Path]:
    dirs = [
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



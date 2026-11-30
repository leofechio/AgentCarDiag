/**
 * platform.js — Console Operacional da Plataforma Integrada de Engenharia Diagnóstica (Etapa 9)
 * Integra:
 * 1. Health Monitor, Spool Integrity & Device Capability Verifier
 * 2. Motor Epistêmico (Observações -> Evidências -> Hipóteses -> Testes -> Confirmações -> Conclusões)
 * 3. Base de Conhecimento Pericial (10 Casos Reais Anonimizados com Pesquisa Multi-Critério)
 * 4. Flight Recorder Adaptativo, Marcadores de Evento & Replay
 */

async function initPlatformDashboard() {
  await Promise.all([
    refreshPlatformHealth(),
    searchKnowledgeCases(),
  ]);
}

async function refreshPlatformHealth() {
  try {
    const res = await fetch('/api/platform/health');
    if (!res.ok) return;
    const data = await res.json();

    const badge = document.getElementById('platform-health-badge');
    if (badge) {
      badge.textContent = data.status || 'HEALTHY';
      badge.style.background = data.status === 'HEALTHY' ? '#10b981' : '#f59e0b';
    }

    const healthBox = document.getElementById('platform-health-summary');
    if (healthBox) {
      const canBuf = (data.storage && data.storage.can_buffer) || {};
      const eb = data.event_bus || {};
      const devs = data.devices || [];
      healthBox.innerHTML = `
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(200px, 1fr)); gap:10px;">
          <div style="background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:10px;">
            <div style="font-size:11px; color:#94a3b8;">ESTADO DO SISTEMA</div>
            <div style="font-size:16px; font-weight:700; color:#10b981; margin-top:4px;">${data.status} (v${data.version})</div>
            <div style="font-size:11px; color:#64748b; margin-top:2px;">Uptime: ${data.uptime_seconds}s | Livre: ${data.storage?.disk_free_mb} MB</div>
          </div>
          <div style="background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:10px;">
            <div style="font-size:11px; color:#94a3b8;">INTEGRIDADE TELEMETRIA &amp; SPOOL</div>
            <div style="font-size:15px; font-weight:700; color:#38bdf8; margin-top:4px;">RAM: ${canBuf.buffer_size || 0}/${canBuf.max_buffer_bound || 5000} | Spool: ${canBuf.spool_frames || 0}</div>
            <div style="font-size:11px; color:#64748b; margin-top:2px;">Recuperados: ${canBuf.recovered_frames_total || 0} | Perdidos: ${canBuf.dropped_frames || 0}</div>
          </div>
          <div style="background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:10px;">
            <div style="font-size:11px; color:#94a3b8;">EVENT BUS (SHA-256)</div>
            <div style="font-size:15px; font-weight:700; color:#a855f7; margin-top:4px;">Seq #${eb.seq_counter || 0} (${eb.published_count || 0} pub)</div>
            <div style="font-size:11px; color:#64748b; margin-top:2px;">Histórico: ${eb.history_size || 0} | Spool Disco: ${eb.spooled_count || 0}</div>
          </div>
          <div style="background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:10px;">
            <div style="font-size:11px; color:#94a3b8;">EQUIPAMENTOS REGISTRADOS</div>
            <div style="font-size:14px; font-weight:700; color:#facc15; margin-top:4px;">${devs.length} Interfaces Verificadas</div>
            <div style="font-size:11px; color:#64748b; margin-top:2px;">vLinker MC+ | DBScar VII | Hantek 1008C | ESP32-S3</div>
          </div>
        </div>
      `;
    }
  } catch (err) {
    console.error('[Platform] Failed to refresh health:', err);
  }
}

async function searchKnowledgeCases() {
  const vehicle = (document.getElementById('kb-filter-vehicle')?.value || '').trim();
  const module = (document.getElementById('kb-filter-module')?.value || '').trim();
  const dtc = (document.getElementById('kb-filter-dtc')?.value || '').trim();
  const protocol = (document.getElementById('kb-filter-protocol')?.value || '').trim();
  const symptom = (document.getElementById('kb-filter-symptom')?.value || '').trim();
  const query = (document.getElementById('kb-filter-query')?.value || '').trim();

  const params = new URLSearchParams();
  if (vehicle) params.set('vehicle', vehicle);
  if (module) params.set('module', module);
  if (dtc) params.set('dtc', dtc);
  if (protocol) params.set('protocol', protocol);
  if (symptom) params.set('symptom', symptom);
  if (query) params.set('query', query);

  try {
    const res = await fetch(`/api/platform/knowledge/cases?${params.toString()}`);
    if (!res.ok) return;
    const data = await res.json();
    renderKnowledgeCases(data.cases || []);
  } catch (err) {
    console.error('[Platform] Error searching knowledge base:', err);
  }
}

function renderKnowledgeCases(cases) {
  const container = document.getElementById('kb-cases-list');
  const countEl = document.getElementById('kb-cases-count');
  if (countEl) countEl.textContent = `${cases.length} caso(s) encontrado(s)`;
  if (!container) return;

  if (!cases.length) {
    container.innerHTML = `<div style="padding:16px; color:#94a3b8; text-align:center;">Nenhum caso real encontrado para os filtros informados.</div>`;
    return;
  }

  container.innerHTML = cases.map(c => {
    const dtcBadges = (c.dtcs || []).map(d =>
      `<span style="background:${d.is_root !== false ? 'rgba(239,68,68,0.2)' : 'rgba(245,158,11,0.2)'}; border:1px solid ${d.is_root !== false ? '#ef4444' : '#f59e0b'}; color:#fff; padding:2px 6px; border-radius:4px; font-size:11px; font-family:monospace;">${d.code} (${d.module})</span>`
    ).join(' ');

    const protoBadges = (c.protocols || []).map(p =>
      `<span style="background:rgba(56,189,248,0.15); border:1px solid rgba(56,189,248,0.4); color:#38bdf8; padding:2px 6px; border-radius:4px; font-size:10px;">${p}</span>`
    ).join(' ');

    return `
      <div style="background:#0f172a; border:1px solid #1e293b; border-radius:8px; padding:12px; margin-bottom:10px;">
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; flex-wrap:wrap;">
          <div>
            <span style="background:#3b82f6; color:#fff; font-weight:700; font-size:11px; padding:2px 7px; border-radius:4px;">${c.case_id}</span>
            <strong style="color:#f8fafc; font-size:13px; margin-left:6px;">${c.title}</strong>
          </div>
          <button class="btn btn-sm" onclick="loadCaseIntoEpistemicWorkbench('${c.case_id}')" style="background:#10b981; color:#000; font-weight:700; font-size:11px; padding:4px 10px; border:none; border-radius:4px; cursor:pointer;">
            🔬 Carregar na Bancada Epistêmica
          </button>
        </div>
        <div style="font-size:11px; color:#94a3b8; margin-top:6px;">
          <strong>Veículo:</strong> ${c.vehicle?.brand} ${c.vehicle?.model} (${c.vehicle?.engine_code || 'N/A'}) | <strong>VIN Anonimizado:</strong> <code>${c.vehicle?.vin_masked}</code> | <strong>Placa:</strong> <code>${c.vehicle?.plate_masked}</code>
        </div>
        <div style="margin-top:6px; display:flex; gap:6px; flex-wrap:wrap;">${protoBadges} ${dtcBadges}</div>
        <div style="margin-top:8px; font-size:12px; color:#cbd5e1; background:#020617; padding:8px; border-radius:6px; border-left:3px solid #10b981;">
          <strong>Veredito Comprovado:</strong> ${c.epistemic_chain?.conclusion || ''}
        </div>
        <div style="margin-top:6px; font-size:11px; color:#94a3b8;">
          <strong>Procedimento Discriminatório:</strong> ${c.procedure || ''}
        </div>
      </div>
    `;
  }).join('');
}

async function loadCaseIntoEpistemicWorkbench(caseId) {
  try {
    const res = await fetch(`/api/platform/knowledge/cases/${caseId}`);
    if (!res.ok) return;
    const c = await res.json();

    const vehInput = document.getElementById('ep-input-vehicle');
    const dtcInput = document.getElementById('ep-input-dtcs');
    const symInput = document.getElementById('ep-input-symptoms');
    const canInput = document.getElementById('ep-input-can-json');

    if (vehInput) vehInput.value = `${c.vehicle?.brand || ''} ${c.vehicle?.model || ''}`.trim();
    if (dtcInput) dtcInput.value = (c.dtcs || []).map(d => d.code).join(', ');
    if (symInput) symInput.value = (c.symptoms || []).join('; ');

    const sampleTele = {};
    if (caseId === 'CASE-005') {
      sampleTele.ltft_idle = 25.0;
      sampleTele.stft_idle = -0.8;
      sampleTele.stft_3500rpm = 8.59;
    } else if (caseId === 'CASE-006') {
      sampleTele.rail_pressure_bar = 7.25;
      sampleTele.hpfp_delta_v = 0.0;
    } else if (caseId === 'CASE-009') {
      sampleTele.map_kpa = 255;
    }
    if (canInput) canInput.value = JSON.stringify(sampleTele);

    await runEpistemicWorkbenchAnalysis();
  } catch (err) {
    console.error('[Platform] Failed to load case into workbench:', err);
  }
}

async function runEpistemicWorkbenchAnalysis() {
  const vehicle = (document.getElementById('ep-input-vehicle')?.value || 'vw_group').trim();
  const dtcsRaw = (document.getElementById('ep-input-dtcs')?.value || '').trim();
  const symRaw = (document.getElementById('ep-input-symptoms')?.value || '').trim();
  const canJsonRaw = (document.getElementById('ep-input-can-json')?.value || '{}').trim();
  const devFamily = document.getElementById('ep-input-device')?.value || 'vlinker_mc_plus';

  const dtcs = dtcsRaw ? dtcsRaw.split(',').map(s => s.trim()).filter(Boolean) : [];
  const symptoms = symRaw ? symRaw.split(';').map(s => s.trim()).filter(Boolean) : [];
  let canTelemetry = {};
  try {
    canTelemetry = canJsonRaw ? JSON.parse(canJsonRaw) : {};
  } catch (_) {
    canTelemetry = {};
  }

  const scopeTelemetry = {};
  if (canTelemetry.hpfp_delta_v !== undefined) {
    scopeTelemetry.hpfp_delta_v = canTelemetry.hpfp_delta_v;
    scopeTelemetry.ch1_peak_v = 11.5;
    scopeTelemetry.ch2_min_during_pulse_v = 11.5;
  }

  try {
    const res = await fetch('/api/platform/epistemic/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: 'workbench_session',
        vehicle_profile: vehicle,
        symptoms,
        dtcs,
        can_telemetry: canTelemetry,
        scope_telemetry: scopeTelemetry,
        device_family: devFamily,
        allow_external_llm: false,
      }),
    });
    if (!res.ok) return;
    const data = await res.json();
    renderEpistemicAnalysisOutput(data);
  } catch (err) {
    console.error('[Platform] Error running epistemic analysis:', err);
  }
}

function renderEpistemicAnalysisOutput(data) {
  const out = document.getElementById('ep-workbench-output');
  if (!out) return;

  const ep = data.epistemic_report || {};
  const rec = data.recommendation || {};

  const obsHtml = (ep.observations || []).map(o => `<li><strong>[${o.type}]</strong> ${o.description}</li>`).join('') || '<li>Nenhuma observação inicial</li>';
  const evHtml = (ep.evidences || []).map(e => `<li><strong>${e.module} (${e.parameter}):</strong> Observado = <code>${e.observed}</code> | Ref = <code>${e.reference}</code></li>`).join('') || '<li>Aguardando coleta de evidências</li>';
  const relHtml = (ep.module_dtc_relations || []).map(r => `<li><strong>Raiz:</strong> ${r.root_module} (<code>${r.root_dtc}</code>) ➔ <strong>Cascata:</strong> ${(r.cascade_modules || []).join(', ')}<br><small style="color:#94a3b8;">${r.mechanism}</small></li>`).join('') || '<li>Sem cascata CAN multi-módulo detectada</li>';
  const hypHtml = (ep.hypotheses || []).map(h => {
    const color = h.status === 'CONFIRMED' ? '#10b981' : (h.status === 'REFUTED' ? '#ef4444' : '#f59e0b');
    return `<li><span style="color:${color}; font-weight:700;">[${h.status} — ${Math.round((h.confidence || 0)*100)}%]</span> ${h.statement}</li>`;
  }).join('') || '<li>Hipóteses aguardando testes discriminatórios</li>';
  const testHtml = (ep.discriminatory_tests || []).map(t => `
    <li style="margin-bottom:6px;">
      <strong>${t.title}</strong> (${t.instrument})<br>
      <span style="color:#cbd5e1;">${t.procedure}</span><br>
      <small style="color:#38bdf8;">Critério: ${t.expected_result}</small>
    </li>
  `).join('') || '<li>Nenhum teste adicional pendente</li>';

  out.innerHTML = `
    <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(300px, 1fr)); gap:10px; margin-top:10px;">
      <div style="background:#020617; border:1px solid #1e293b; border-radius:8px; padding:10px;">
        <div style="font-size:12px; font-weight:700; color:#38bdf8; margin-bottom:6px;">1. OBSERVAÇÕES &amp; SINTOMAS</div>
        <ul style="margin:0; padding-left:18px; font-size:12px; color:#cbd5e1;">${obsHtml}</ul>
      </div>
      <div style="background:#020617; border:1px solid #1e293b; border-radius:8px; padding:10px;">
        <div style="font-size:12px; font-weight:700; color:#a855f7; margin-bottom:6px;">2. EVIDÊNCIAS TÉCNICAS &amp; RELAÇÕES CAUSAIS</div>
        <ul style="margin:0; padding-left:18px; font-size:12px; color:#cbd5e1;">${evHtml}</ul>
        <div style="font-size:11px; font-weight:700; color:#f59e0b; margin-top:8px;">Topologia Raiz vs. Cascata CAN:</div>
        <ul style="margin:4px 0 0 0; padding-left:18px; font-size:11px; color:#cbd5e1;">${relHtml}</ul>
      </div>
      <div style="background:#020617; border:1px solid #1e293b; border-radius:8px; padding:10px;">
        <div style="font-size:12px; font-weight:700; color:#facc15; margin-bottom:6px;">3. HIPÓTESES &amp; 4. TESTES DISCRIMINATÓRIOS</div>
        <ul style="margin:0; padding-left:18px; font-size:12px; color:#cbd5e1;">${hypHtml}</ul>
        <div style="font-size:11px; font-weight:700; color:#38bdf8; margin-top:8px;">Testes Discriminatórios Propostos:</div>
        <ul style="margin:4px 0 0 0; padding-left:18px; font-size:11px; color:#cbd5e1;">${testHtml}</ul>
      </div>
    </div>
    <div style="margin-top:10px; background:rgba(16,185,129,0.1); border:1px solid #10b981; border-radius:8px; padding:12px;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <strong style="color:#10b981; font-size:13px;">5 &amp; 6. CONFIRMAÇÃO E CONCLUSÃO PERICIAL (${rec.certeza_pct || 0}% Confiança | Modo: ${data.execution_mode})</strong>
        <span style="font-size:11px; background:#065f46; color:#a7f3d0; padding:2px 8px; border-radius:4px;">Guardrail Anti-Alucinação: ${rec.guardrail_verified ? 'VERIFICADO ✔' : 'SANITIZADO ⚠️'}</span>
      </div>
      <div style="font-size:13px; color:#f8fafc; margin-top:6px; font-weight:600;">${rec.veredicto_principal || ''}</div>
    </div>
  `;
}

async function verifyHardwarePinCapabilityUI() {
  const family = document.getElementById('hw-cap-family')?.value || 'vlinker_mc_plus';
  const proto = document.getElementById('hw-cap-proto')?.value || 'ISO_14230_4_KWP_FAST';
  const pin = parseInt(document.getElementById('hw-cap-pin')?.value || '7', 10);
  const resBox = document.getElementById('hw-cap-result');
  if (!resBox) return;

  try {
    const res = await fetch('/api/platform/devices/verify-capability', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device_family: family, protocol: proto, obd_pin: pin }),
    });
    const data = await res.json();
    const ok = data.supported;
    resBox.innerHTML = `
      <div style="padding:10px; border-radius:6px; border:1px solid ${ok ? '#10b981' : '#ef4444'}; background:${ok ? 'rgba(16,185,129,0.1)' : 'rgba(239,68,68,0.12)'}; font-size:12px;">
        <strong style="color:${ok ? '#10b981' : '#ef4444'};">${ok ? '✔ SUPORTADO FISICAMENTE' : '✘ INCOMPATIBILIDADE FÍSICA DE PINO DETECTADA'}</strong>
        <div style="margin-top:4px; color:#e2e8f0;">${data.reason || data.notes || ''}</div>
        ${data.recommended_device ? `<div style="margin-top:4px; color:#facc15;">➔ Equipamento Recomendado: <code>${data.recommended_device}</code> (${data.dbscar_opcode_suggestion || ''})</div>` : ''}
      </div>
    `;
  } catch (err) {
    console.error('[Platform] Capability check error:', err);
  }
}

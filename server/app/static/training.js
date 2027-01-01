/* training.js — Interface do Laboratório de Diagnóstico Automotivo (v1) */
(function () {
  let activeSessionId = null;

  function esc(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  async function loadTrainingDashboard() {
    try {
      const [dashRes, casesRes, replayRes, savingsRes] = await Promise.all([
        fetch('/api/training/dashboard'),
        fetch('/api/training/cases'),
        fetch('/api/training/replay/summary'),
        fetch('/api/fleet/teltonika/fmc650/savings-dashboard'),
      ]);
      const dash = await dashRes.json();
      const casesData = await casesRes.json();
      const replayData = await replayRes.json();
      const savingsData = savingsRes.ok ? await savingsRes.json() : null;

      const elComp = document.getElementById('tr-kpi-completed');
      const elPass = document.getElementById('tr-kpi-passrate');
      const elAvg = document.getElementById('tr-kpi-avg');
      const elRuns = document.getElementById('tr-kpi-runs');
      if (elComp) elComp.textContent = `${dash.completed_cases ?? 0} / ${dash.available_cases ?? 25}`;
      if (elPass) elPass.textContent = `${dash.pass_rate_pct ?? 0}%`;
      if (elAvg) elAvg.textContent = `${dash.avg_score ?? 0} / 100`;
      if (elRuns) elRuns.textContent = `${dash.total_runs ?? 0}`;

      renderEvolutionChart(dash.evolution || []);
      renderRecurringErrors(dash.recurring_errors || {});
      renderCasesTable(casesData.cases || []);
      renderReplayPanels(replayData || {});
      if (savingsData) renderFmc650SavingsPanel(savingsData);
    } catch (err) {
      console.error('[TrainingUI] Erro ao carregar dashboard:', err);
    }
  }

  function renderEvolutionChart(evolution) {
    const container = document.getElementById('tr-evolution-chart');
    if (!container) return;
    if (!evolution.length) {
      container.innerHTML = '<div style="color:var(--text-muted); padding:24px 0;">Nenhuma execução registrada ainda.</div>';
      return;
    }
    const w = 620, h = 160, pad = 24;
    const pts = evolution.map((e, i) => {
      const x = evolution.length === 1 ? w / 2 : pad + (i / (evolution.length - 1)) * (w - 2 * pad);
      const y = h - pad - ((Math.max(0, Math.min(100, e.score || 0)) / 100) * (h - 2 * pad));
      return { x, y, score: e.score, case_id: e.case_id, ver: e.agent_version, passed: e.passed };
    });
    const polyline = pts.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
    const y70 = (h - pad - (0.7 * (h - 2 * pad))).toFixed(1);
    const dots = pts.map(p =>
      `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="${p.passed ? '#10b981' : '#ef4444'}">` +
      `<title>${esc(p.case_id)} (${esc(p.ver)}): ${esc(p.score)}/100</title></circle>`
    ).join('');

    container.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" style="width:100%; height:170px; display:block;">
        <line x1="${pad}" y1="${y70}" x2="${w - pad}" y2="${y70}" stroke="#f59e0b" stroke-dasharray="4 4" stroke-opacity="0.6"/>
        <text x="${w - pad - 2}" y="${Number(y70) - 4}" text-anchor="end" fill="#f59e0b" font-size="10">Meta 70 pts</text>
        <polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${polyline}"/>
        ${dots}
      </svg>`;
  }

  function renderRecurringErrors(errors) {
    const container = document.getElementById('tr-recurring-errors');
    if (!container) return;
    const entries = Object.entries(errors);
    if (!entries.length) {
      container.innerHTML = '<div style="color:#10b981;">✅ Nenhum erro recorrente registrado!</div>';
      return;
    }
    container.innerHTML = entries.map(([name, count]) => `
      <div style="display:flex; justify-content:space-between; align-items:center; background:rgba(239,68,68,0.1); border:1px solid rgba(239,68,68,0.3); padding:6px 10px; border-radius:6px;">
        <span style="color:#fca5a5;">${esc(name)}</span>
        <strong style="color:#ef4444;">${esc(count)}x</strong>
      </div>`).join('');
  }

  function renderCasesTable(cases) {
    const container = document.getElementById('tr-cases-table');
    if (!container) return;
    const rows = cases.map(c => `
      <tr style="border-bottom:1px solid var(--border-subtle);">
        <td style="padding:7px 6px; font-weight:700; color:#38bdf8;">${esc(c.id)}</td>
        <td style="padding:7px 6px;">${esc(c.title)} ${c.progressive ? '<span style="font-size:10px; background:#a855f7; color:#fff; padding:1px 5px; border-radius:4px;">Progressivo</span>' : ''}</td>
        <td style="padding:7px 6px; color:var(--text-muted);">${esc(c.system)}</td>
        <td style="padding:7px 6px; text-align:right;">
          <button type="button" class="btn btn-secondary" data-case-id="${esc(c.id)}" style="padding:4px 8px; font-size:11px;">▶ Abrir</button>
        </td>
      </tr>`).join('');
    container.innerHTML = `
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <thead><tr style="text-align:left; color:var(--text-muted); border-bottom:1px solid var(--border-subtle);">
          <th style="padding:6px;">ID</th><th style="padding:6px;">Cenário</th><th style="padding:6px;">Sistema</th><th style="padding:6px;"></th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
    container.querySelectorAll('button[data-case-id]').forEach(btn => {
      btn.addEventListener('click', () => startTrainingCaseUI(btn.dataset.caseId));
    });
  }

  async function startTrainingCaseUI(caseId) {
    const box = document.getElementById('tr-live-session');
    if (!box) return;
    box.innerHTML = 'Iniciando sessão isolada...';
    const res = await fetch('/api/training/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ case_id: caseId }),
    });
    const brief = await res.json();
    activeSessionId = brief.session_id;
    const btns = (brief.available_actions || []).map(a =>
      `<button type="button" class="btn btn-secondary" data-measure-action="${esc(a)}" style="padding:4px 8px; font-size:11px;">${esc(a)}</button>`
    ).join('');
    box.innerHTML = `
      <div style="margin-bottom:8px;"><strong style="color:#38bdf8;">${esc(brief.case_id)}</strong> — ${esc(brief.title)}</div>
      <div style="margin-bottom:8px; color:#cbd5e1;"><strong>Veículo:</strong> ${esc(brief.vehicle_profile?.name || '')} (${esc(brief.vehicle_profile?.protocol || '')})</div>
      <ul style="margin:0 0 10px 16px; padding:0; color:#e2e8f0;">${(brief.symptoms || []).map(s => `<li>${esc(s)}</li>`).join('')}</ul>
      <div style="display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px;">${btns}</div>
      <pre id="tr-measure-log" style="background:#0f172a; border:1px solid #334155; border-radius:6px; padding:8px; max-height:200px; overflow:auto; font-size:11px; color:#93c5fd;">Aguardando medições...</pre>`;
    box.querySelectorAll('button[data-measure-action]').forEach(btn => {
      btn.addEventListener('click', () => runTrainingMeasureUI(btn.dataset.measureAction));
    });
  }

  async function runTrainingMeasureUI(action) {
    if (!activeSessionId) return;
    const logEl = document.getElementById('tr-measure-log');
    const res = await fetch(`/api/training/sessions/${activeSessionId}/measure`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }),
    });
    const data = await res.json();
    if (logEl) {
      if (logEl.textContent === 'Aguardando medições...') logEl.textContent = '';
      logEl.textContent += `[${action}] ${JSON.stringify(data)}\n`;
      logEl.scrollTop = logEl.scrollHeight;
    }
  }

  function renderReplayPanels(replay) {
    const dbscarEl = document.getElementById('tr-replay-dbscar');
    if (dbscarEl) {
      const items = replay.dbscar_reports || [];
      dbscarEl.innerHTML = items.length ? items.map(r => `
        <div style="background:#0f172a; border:1px solid #334155; border-radius:8px; padding:10px;">
          <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
            <strong style="color:#e2e8f0;">${esc(r.file)}</strong>
            <span style="font-size:11px; color:${r.cold_boot_6704_detected ? '#f59e0b' : '#10b981'};">
              ${r.cold_boot_6704_detected ? '⚠️ Cold-Boot 67 04' : '✅ Sessão OK'}
            </span>
          </div>
          <div style="color:var(--text-muted); font-size:11px;">
            Porta: <code>${esc(r.port)}</code> • FW: <strong>${esc(r.firmware || '—')}</strong> • Checksum 55 AA: <strong>${esc(r.frames_checksum_valid)}/${esc(r.frames_checked)}</strong> • Latência: <strong>${esc(r.avg_latency_ms)} ms</strong> (máx ${esc(r.max_latency_ms)} ms)
          </div>
        </div>`).join('') : '<div style="color:var(--text-muted);">Nenhuma captura DBScar encontrada.</div>';
    }

    const fleetEl = document.getElementById('tr-replay-fleet');
    if (fleetEl) {
      const flights = replay.flight_reports || [];
      fleetEl.innerHTML = flights.length ? flights.map(f => {
        const sevColor = f.severity === 'CRITICO_PARADA' ? '#ef4444' : (f.severity === 'PREVENTIVA' ? '#f59e0b' : '#10b981');
        const markersHtml = Object.entries(f.active_markers || {}).map(([k, v]) =>
          `<span style="background:rgba(245,158,11,0.15); border:1px solid rgba(245,158,11,0.4); color:#fcd34d; padding:2px 6px; border-radius:4px; font-size:10px;">${esc(k)}: ${esc(v)}x</span>`
        ).join(' ');
        return `
        <div style="background:#0f172a; border:1px solid #334155; border-radius:8px; padding:10px;">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
            <strong style="color:#e2e8f0;">${esc(f.session_id || f.file)}</strong>
            <span style="font-size:11px; font-weight:700; color:${sevColor};">${esc(f.severity)} • Saúde ${esc(f.health_score)}/100</span>
          </div>
          <div style="color:var(--text-muted); font-size:11px; margin-bottom:6px;">
            Amostras: <strong>${esc(f.total_samples)}</strong> • Máx RPM: <strong>${esc(f.max_rpm)}</strong> • Máx Vel: <strong>${esc(f.max_speed_kmh)} km/h</strong>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:6px; margin-bottom:6px;">${markersHtml}</div>
          <ul style="margin:0 0 0 16px; padding:0; color:#cbd5e1; font-size:11px;">
            ${(f.fleet_actions || []).map(a => `<li>${esc(a)}</li>`).join('')}
          </ul>
        </div>`;
      }).join('') : '<div style="color:var(--text-muted);">Nenhum flight log encontrado.</div>';
    }
  }

  function renderFmc650SavingsPanel(data) {
    const badge = document.getElementById('tr-fmc650-eur-badge');
    const panel = document.getElementById('tr-fmc650-savings-panel');
    if (badge) {
      const eur = Number(data.estimated_savings_eur || 0).toLocaleString('pt-BR');
      badge.textContent = `${eur} € salvos (${data.prevented_breakdowns_count || 0} quebras evitadas)`;
    }
    if (!panel) return;
    const warnings = data.active_warnings || [];
    if (!warnings.length) {
      panel.innerHTML = `<div style="color:var(--text-muted);">Caminhões monitorados: <strong>${esc(data.total_trucks_monitored || 0)}</strong> • Nenhuma degradação silenciosa ativa no momento.</div>`;
      return;
    }
    panel.innerHTML = warnings.map(w => `
      <div style="background:#0f172a; border:1px solid rgba(245,158,11,0.4); border-radius:8px; padding:10px;">
        <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
          <strong style="color:#fcd34d;">⚠️ ${esc(w.plate)} — ${esc(w.title)}</strong>
          <span style="color:#10b981; font-weight:700;">+${esc(w.estimated_savings_eur)} € salvos</span>
        </div>
        <div style="color:#cbd5e1; font-size:11px; margin-bottom:4px;">${esc(w.evidence)} • <em>${esc(w.lead_time)}</em></div>
        <div style="color:#93c5fd; font-size:11px;">Ação preventiva: ${esc(w.action)}</div>
      </div>`).join('');
  }

  window.loadTrainingDashboard = loadTrainingDashboard;
  window.startTrainingCaseUI = startTrainingCaseUI;
  window.runTrainingMeasureUI = runTrainingMeasureUI;
})();

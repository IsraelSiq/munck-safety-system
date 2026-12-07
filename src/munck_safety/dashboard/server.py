"""
Dashboard HTTP para auditoria e gestão — Fase 2.

Servidor leve usando apenas stdlib (http.server).
Sem dependências externas — roda no Jetson sem pip adicional.

Endpoints:
  GET  /                        → dashboard HTML (SPA inline)
  GET  /api/events              → lista paginada (JSON)
  GET  /api/events?kind=X&...   → filtros: kind, severity, camera_id, zone_id
  GET  /api/summary             → contagens por kind/severity + recentes
  GET  /api/export.csv          → exportação CSV
  GET  /snapshots/<file>        → serve snapshot JPEG registrado em um evento
  GET  /camera/<id>/stream      → MJPEG stream da câmera (frames do YOLO)
  GET  /api/zone-frame/<id>     → JPEG sem anotações para demarcação
  GET  /api/zones/<id>          → polígonos de intrusão da câmera
  POST /api/zones/<id>          → salva um polígono (Control Token)
  GET  /events/stream           → SSE stream de eventos em tempo real

Acesso: somente loopback — sem autenticação nem TLS; não expor à rede.
"""
from __future__ import annotations

import json
import queue
import secrets
import select
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext, suppress
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NotRequired, TypedDict

from munck_safety.alarm.manager import SNAPSHOT_DIRNAME, SNAPSHOT_NAME_RE
from munck_safety.config import DashboardConfig, HealthConfig, ZoneConfig
from munck_safety.dashboard.store import EventStore
from munck_safety.logging_cfg import get_logger
from munck_safety.models import CameraHealth, EventKind, SafetyEvent, Severity
from munck_safety.rules.zone_editor import MAX_ZONE_POINTS, ZoneConflict, ZoneEditor

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# HTML do dashboard (SPA inline — sem build step)
# ---------------------------------------------------------------------------

_HTML = (
    r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Munck Safety — Dashboard</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;min-height:100vh}
  header{
    background:#1e293b;padding:.85rem 2rem;display:flex;align-items:center;
    flex-wrap:wrap;gap:.75rem;border-bottom:1px solid #334155
  }
  header h1{font-size:1.2rem;font-weight:700;color:#f8fafc}
  .pill{
    font-size:.75rem;font-weight:600;padding:.25rem .6rem;border-radius:999px;
    border:1px solid #334155;background:#0f172a
  }
  .pill.ok{color:#4ade80;border-color:#166534;background:#052e16}
  .pill.warn{color:#fbbf24;border-color:#92400e;background:#451a03}
  .pill.err{color:#fca5a5;border-color:#991b1b;background:#450a0a}
  .pill.inactive{color:#cbd5e1;border-color:#475569;background:#1e293b}
  .op-controls{display:none;align-items:center;gap:.5rem}
  .op-controls.show{display:flex}
  .op-btn{
    background:#334155;color:#f8fafc;border:1px solid #475569;padding:.28rem .7rem;
    border-radius:.35rem;cursor:pointer;font-size:.75rem;font-weight:600
  }
  .op-btn:hover:not(:disabled){background:#475569}
  .op-btn:disabled{opacity:.5;cursor:not-allowed}
  #status{margin-left:auto;font-size:.75rem;color:#94a3b8}
  .ok{color:#4ade80} .warn{color:#fb923c} .err{color:#f87171}
  .conn-banner{
    display:none;background:#1e1b4b;color:#fecaca;padding:.55rem 2rem;
    font-weight:600;font-size:.85rem;align-items:center;gap:.75rem;
    border-bottom:2px solid #f87171
  }
  .conn-banner.show{display:flex}
  .model-banner{
    display:none;background:#7f1d1d;color:#fef2f2;padding:.6rem 2rem;
    font-weight:700;font-size:.9rem;align-items:center;gap:.75rem;
    border-bottom:2px solid #ef4444
  }
  .model-banner.show{display:flex}
  .alarm-banner{
    display:none;padding:.65rem 2rem;font-weight:700;font-size:.95rem;
    align-items:center;gap:1rem
  }
  .alarm-banner.show{display:flex}
  .alarm-banner.critical{background:#ef4444;color:#fff}
  .alarm-banner.attention{background:#f59e0b;color:#0f172a}
  .alarm-banner.stale{
    background:#334155;color:#f8fafc;border-bottom:2px solid #f59e0b
  }
  .alarm-banner button{
    margin-left:auto;border:none;padding:.32rem .85rem;border-radius:.25rem;
    cursor:pointer;font-weight:700
  }
  .alarm-banner.critical button{background:#fff;color:#ef4444}
  .alarm-banner.attention button{background:#0f172a;color:#fef3c7}
  .alarm-banner.stale button{background:#0f172a;color:#f8fafc}
  .cameras{
    display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));
    gap:1rem;padding:1rem 2rem
  }
  .cam-card{
    background:#1e293b;border-radius:.5rem;overflow:hidden;border:2px solid #334155
  }
  .cam-card.healthy{border-color:#22c55e80}
  .cam-card.offline{border-color:#f8717180}
  .cam-card.attention{border-color:#f59e0b;box-shadow:0 0 12px #f59e0b80}
  .cam-card.alarm{border-color:#ef4444;box-shadow:0 0 12px #ef444480}
  .cam-header{
    padding:.45rem .8rem;display:flex;align-items:center;justify-content:space-between;
    border-bottom:1px solid #0f172a
  }
  .cam-card h3{font-size:.75rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.05em}
  .cam-pill{
    font-size:.65rem;font-weight:700;padding:.12rem .45rem;border-radius:3px;
    text-transform:uppercase;letter-spacing:.04em
  }
  .cam-pill.ok{background:#052e16;color:#4ade80}
  .cam-pill.warn{background:#451a03;color:#fbbf24}
  .cam-pill.err{background:#450a0a;color:#fca5a5}
  .cam-view{
    position:relative;background:#0f172a;min-height:200px;display:flex;
    align-items:center;justify-content:center
  }
  .cam-card img{width:100%;display:block;background:#0f172a;min-height:200px;object-fit:contain}
  .cam-card.offline img{opacity:.35;filter:grayscale(80%)}
  .cam-overlay{
    position:absolute;inset:0;display:none;align-items:center;justify-content:center;
    text-align:center;padding:1rem;font-size:.82rem;font-weight:600;
    background:#0f172ab8;color:#e2e8f0
  }
  .cam-overlay.show{display:flex}
  .cam-card .cam-status{padding:.35rem .8rem;font-size:.72rem}
  .cam-tools{display:flex;gap:.45rem;align-items:center}
  .zone-btn,.zone-dialog select{
    font:inherit;color:#e2e8f0;background:#1e293b;border:1px solid #64748b;
    border-radius:.4rem;padding:.4rem .65rem
  }
  .zone-btn{cursor:pointer}
  .zone-btn:disabled{opacity:.5;cursor:default}
  .cam-tools .zone-btn{font-size:.7rem;padding:.18rem .4rem;white-space:nowrap}
  .zone-dialog{
    margin:auto;width:min(58rem,calc(100% - 2rem));max-height:calc(100% - 2rem);
    color:#e2e8f0;background:#0f172a;border:1px solid #475569;border-radius:.8rem;
    padding:clamp(.8rem,2vw,1.35rem);box-shadow:0 18px 65px #020617b0
  }
  .zone-dialog::backdrop{background:#020617c9}
  .zone-title,.zone-actions,.zone-toolbar,.zone-legend{
    display:flex;align-items:center;gap:.65rem;flex-wrap:wrap
  }
  .zone-title{justify-content:space-between;margin-bottom:.65rem}
  .zone-title h2{color:#f8fafc;font-size:1.2rem}
  .zone-title p,.zone-help{color:#cbd5e1;font-size:.82rem;margin-top:.2rem}
  .zone-toolbar{margin:.75rem 0;font-size:.85rem}
  .zone-legend{margin-left:auto;color:#cbd5e1}
  .zone-legend span::before{
    display:inline-block;content:'';background:currentColor;width:.65em;height:.65em;
    border-radius:50%;margin-right:.35rem
  }
  .zone-n1{color:#fbbf24}
  .zone-n2{color:#fb7185}
  .zone-photo{position:relative;width:fit-content;max-width:100%;margin:auto}
  .zone-photo img{display:block;width:auto;max-width:100%;max-height:57vh;border-radius:.3rem}
  .zone-photo svg{
    position:absolute;inset:0;width:100%;height:100%;cursor:crosshair;touch-action:none
  }
  .zone-photo svg [data-vertex]{cursor:grab}
  .zone-actions{margin-top:.75rem}
  .zone-save{margin-left:auto;background:#1d4ed8;border-color:#60a5fa}
  .zone-message{font-size:.85rem;min-height:1.35rem;margin-top:.55rem;color:#bfdbfe}
  .zone-message.error{color:#fda4af}
  .summary{
    display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));
    gap:.75rem;padding:0 2rem 1rem
  }
  .card{background:#1e293b;border-radius:.5rem;padding:1rem;border-left:4px solid #3b82f6}
  .card h3{font-size:.7rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.05em}
  .card p{font-size:1.6rem;font-weight:700;margin-top:.25rem}
  .card.danger{border-left-color:#ef4444} .card.warn{border-left-color:#f59e0b}
  .log-section{padding:0 2rem 1rem}
  .log-section h2{
    font-size:.8rem;color:#94a3b8;text-transform:uppercase;letter-spacing:.05em;
    margin-bottom:.5rem
  }
  .log-list{
    background:#1e293b;border-radius:.5rem;max-height:280px;overflow-y:auto;
    font-size:.78rem;font-family:monospace
  }
  .log-item{
    padding:.35rem .8rem;border-bottom:1px solid #0f172a;display:flex;
    gap:.5rem;align-items:baseline
  }
  .log-item.INTRUSION_START{background:#2d0a0a}
  .log-item.ATTENTION_START{background:#2d1f06}
  .log-item .time{color:#cbd5e1;flex-shrink:0;font-size:.7rem}
  .log-item .badge{
    padding:.1rem .4rem;border-radius:3px;font-size:.65rem;font-weight:700;flex-shrink:0
  }
  .INTRUSION_START .badge,.INTRUSION_END .badge{background:#ef4444;color:#fff}
  .ATTENTION_START .badge,.ATTENTION_END .badge{background:#f59e0b;color:#0f172a}
  .HEARTBEAT .badge,.SYSTEM_READY .badge{background:#1e3a5f;color:#93c5fd}
  .OPERATION_START .badge,.OPERATION_END .badge{background:#334155;color:#e2e8f0}
  .STREAM_LOST .badge,.CAMERA_OFFLINE .badge,.MODEL_UNAVAILABLE .badge{
    background:#78350f;color:#fcd34d
  }
  .log-item .msg{color:#cbd5e1}
</style>
</head>
<body>
<header>
  <h1>🏗️ Munck Safety</h1>
  <span id="conn-status" class="pill warn">⏳ Conectando SSE…</span>
  <div id="op-controls" class="op-controls">
    <span id="op-badge" class="pill inactive">⏸️ Operação inativa</span>
    <button id="op-toggle" class="op-btn" type="button">Ativar operação</button>
  </div>
  <span id="status">—</span>
</header>

<div class="conn-banner" id="sse-banner">
  <span>🔌 Conexão SSE desconectada — eventos em tempo real interrompidos. Reconectando…</span>
</div>

<div class="model-banner" id="model-banner">
  <span>Modelo de detecção indisponível — monitoramento de zonas (N1/N2) suspenso.</span>
</div>

<div class="alarm-banner" id="alarm-banner">
  <span id="alarm-msg">🚨 INTRUSÃO DETECTADA</span>
  <button id="alarm-ack" type="button">Reconhecer</button>
</div>

<div class="cameras" id="cameras"></div>

<div class="summary">
  <div class="card danger"><h3>Intrusões</h3><p id="s-intrusions">0</p></div>
  <div class="card warn"><h3>Câmeras Online</h3><p id="s-cameras">0</p></div>
  <div class="card"><h3>Tempo ativo</h3><p id="s-uptime">0s</p></div>
</div>

<div class="log-section">
  <h2>Log de Eventos</h2>
  <div class="log-list" id="log-list"></div>
</div>

<dialog class="zone-dialog" id="zone-editor" aria-labelledby="zone-heading">
  <div class="zone-title">
    <div><h2 id="zone-heading">Calibrar zonas de intrusão</h2><p id="zone-camera"></p></div>
    <button class="zone-btn" id="zone-close" type="button">Fechar</button>
  </div>
  <div class="zone-toolbar">
    <label for="zone-select">Polígono</label>
    <select id="zone-select" disabled></select>
    <div class="zone-legend"><span class="zone-n1">N1 · Atenção</span>
      <span class="zone-n2">N2 · Perigo</span></div>
  </div>
  <div class="zone-photo" id="zone-photo" hidden>
    <img id="zone-image" alt="Imagem da câmera para demarcar as zonas">
    <svg id="zone-overlay" aria-hidden="true"></svg>
  </div>
  <p class="zone-help">Imagem congelada para edição. Clique para adicionar vértices, arraste
    para ajustar ou redesenhe do zero. As alterações afetam os alertas assim que são salvas.</p>
  <p class="zone-message" id="zone-operation"></p>
  <p class="zone-message" id="zone-area" aria-live="polite"></p>
  <label class="zone-help" for="zone-confirm">
    <input type="checkbox" id="zone-confirm" disabled>
    Confirmo a mudança de cobertura deste polígono.
  </label>
  <div class="zone-actions">
    <button class="zone-btn" id="zone-undo" type="button" disabled>Remover último vértice</button>
    <button class="zone-btn" id="zone-redraw" type="button" disabled>Redesenhar</button>
    <button class="zone-btn zone-save" id="zone-save" type="button" disabled>Salvar zona</button>
  </div>
  <p class="zone-message" id="zone-message" role="status" aria-live="polite"></p>
</dialog>

<script>
const MAX_LOG = 200;
const CONTROL_TOKEN = '__CONTROL_TOKEN__';
let intrusions = 0;
let startTime = Date.now();
let eventSource = null;
let reconnectTimer = null;
let sseConnected = false;
let sseWasDisconnected = false;
let statsInFlight = false;
let streamEpoch = 0;
let modelAvailable = true;
let operationActive = null;
let operationToggleable = false;
let opBusy = false;
let acknowledgedCritical = false;
let acknowledgedAttention = false;
let displayedBannerKind = null;
const activeIntrusions = new Map();
const activeAttentions = new Map();
const cameraOnline = new Map();
const seenEventIds = new Set();

function alertKey(cam, zone, track) {
  return String(cam) + '|' + String(zone) + '|' + String(track);
}

function formatAlertTarget(track, cam, zone) {
  return 'Pessoa #' + track + (cam ? ' | ' + cam : '') + (zone ? ' | ' + zone : '');
}

function markAllCamerasDisconnected() {
  document.querySelectorAll('.cam-card').forEach((card) => {
    const camId = card.id.startsWith('cam-') ? card.id.slice(4) : '';
    if (camId) cameraOnline.set(camId, false);
    card.classList.remove('healthy', 'alarm', 'attention');
    card.classList.add('offline');
    const pill = card.querySelector('.cam-pill');
    const edit = card.querySelector('.zone-btn');
    if (edit) edit.disabled = true;
    const status = card.querySelector('.cam-status');
    const overlay = card.querySelector('.cam-overlay');
    if (pill) {
      pill.textContent = 'Sem conexão';
      pill.className = 'cam-pill warn';
    }
    if (status) {
      status.textContent = '⚠️ SSE desconectado — quadro congelado';
      status.className = 'cam-status warn';
    }
    if (overlay) {
      overlay.textContent = 'Conexão perdida — aguardando reconexão…';
      overlay.classList.add('show');
    }
  });
  renderAlerts();
}

function setSSEState(state) {
  const pill = document.getElementById('conn-status');
  const banner = document.getElementById('sse-banner');
  sseConnected = state === 'connected';
  if (state === 'connected') {
    pill.textContent = '✅ SSE conectado';
    pill.className = 'pill ok';
    banner.classList.remove('show');
  } else if (state === 'disconnected') {
    pill.textContent = '🔴 SSE desconectado — reconectando…';
    pill.className = 'pill err';
    banner.classList.add('show');
    markAllCamerasDisconnected();
  } else {
    pill.textContent = '⏳ Conectando SSE…';
    pill.className = 'pill warn';
    banner.classList.remove('show');
  }
}

function connectSSE() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (eventSource) eventSource.close();
  eventSource = new EventSource('/events/stream');

  eventSource.onopen = () => {
    if (sseWasDisconnected) {
      sseWasDisconnected = false;
      streamEpoch++;
    }
    setSSEState('connected');
    updateStats();
  };

  eventSource.onerror = () => {
    sseWasDisconnected = true;
    setSSEState('disconnected');
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    if (!reconnectTimer) {
      reconnectTimer = setTimeout(connectSSE, 3000);
    }
  };

  eventSource.addEventListener('event', (e) => {
    const data = JSON.parse(e.data);
    handleEvent(data);
  });

  eventSource.addEventListener('ping', () => {});
}

function renderModelState() {
  const banner = document.getElementById('model-banner');
  if (banner) banner.classList.toggle('show', !modelAvailable);
  renderOperationState();
}

function renderOperationState() {
  if (zoneSession) renderZoneReview();
  const wrap = document.getElementById('op-controls');
  const badge = document.getElementById('op-badge');
  const btn = document.getElementById('op-toggle');
  if (operationActive === null) {
    wrap.classList.remove('show');
    return;
  }
  wrap.classList.add('show');
  if (operationActive && !modelAvailable) {
    badge.textContent = '🔴 Operação degradada (modelo indisponível)';
    badge.className = 'pill err';
    btn.textContent = 'Desativar operação';
  } else if (operationActive) {
    badge.textContent = '🟢 Operação ativa';
    badge.className = 'pill ok';
    btn.textContent = 'Desativar operação';
  } else {
    badge.textContent = '⏸️ Operação inativa (alertas pausados)';
    badge.className = 'pill inactive';
    btn.textContent = 'Ativar operação';
  }
  btn.style.display = operationToggleable ? '' : 'none';
  btn.disabled = opBusy;
}

function toggleOperation() {
  if (opBusy || operationActive === null || !operationToggleable) return;
  const nextState = !operationActive;
  if (!nextState && typeof window.confirm === 'function') {
    const ok = window.confirm(
      'Desativar operação? Os alertas de zona (N1/N2) serão pausados.'
    );
    if (!ok) return;
  }
  opBusy = true;
  renderOperationState();
  fetch('/api/operation', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Dashboard-Token': CONTROL_TOKEN,
    },
    body: JSON.stringify({active: nextState}),
  })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status))))
    .then((d) => {
      if (typeof d.operation_active === 'boolean') {
        operationActive = d.operation_active;
        if (!operationActive) {
          activeIntrusions.clear();
          activeAttentions.clear();
          acknowledgedCritical = false;
          acknowledgedAttention = false;
          renderAlerts();
        }
      }
    })
    .catch((err) => {
      const detail = err && err.message ? ' (' + err.message + ')' : '';
      document.getElementById('status').textContent = 'Erro ao alterar operação' + detail;
    })
    .finally(() => {
      opBusy = false;
      renderOperationState();
    });
}

function removeAlert(map, cam, zone, track) {
  const key = alertKey(cam, zone, track);
  if (map.delete(key)) return;
  for (const [k, item] of map.entries()) {
    if ((!cam || item.cam === cam) && (!zone || item.zone === zone) &&
        (track === '' || String(item.track) === String(track))) {
      map.delete(k);
    }
  }
}

function isCameraLive(camId) {
  return !camId || cameraOnline.get(camId) !== false;
}

function renderAlerts() {
  const banner = document.getElementById('alarm-banner');
  const msgEl = document.getElementById('alarm-msg');

  const liveIntrusions = [];
  const staleIntrusions = [];
  const alarmCams = new Set();
  for (const item of activeIntrusions.values()) {
    if (isCameraLive(item.cam)) {
      liveIntrusions.push(item);
      if (item.cam) alarmCams.add(item.cam);
    } else {
      staleIntrusions.push(item);
    }
  }

  const liveAttentions = [];
  const staleAttentions = [];
  const attentionCams = new Set();
  for (const item of activeAttentions.values()) {
    if (isCameraLive(item.cam)) {
      liveAttentions.push(item);
      if (item.cam) attentionCams.add(item.cam);
    } else {
      staleAttentions.push(item);
    }
  }

  const hasLiveCritical = liveIntrusions.length > 0 && !acknowledgedCritical;
  const hasLiveAttention = liveAttentions.length > 0 && !acknowledgedAttention;
  const hasStaleCritical = staleIntrusions.length > 0 && !acknowledgedCritical;
  const hasStaleAttention = staleAttentions.length > 0 && !acknowledgedAttention;

  document.querySelectorAll('.cam-card').forEach((card) => {
    const camId = card.id.startsWith('cam-') ? card.id.slice(4) : '';
    const isOffline = card.classList.contains('offline');
    const showAlarm = !isOffline && hasLiveCritical && alarmCams.has(camId);
    const showAttention = !isOffline && !showAlarm && hasLiveAttention && attentionCams.has(camId);
    card.classList.toggle('alarm', showAlarm);
    card.classList.toggle('attention', showAttention);
  });

  if (hasLiveCritical) {
    const latest = liveIntrusions[liveIntrusions.length - 1];
    const extra = liveIntrusions.length > 1 ? ' (+' + (liveIntrusions.length - 1) + ')' : '';
    msgEl.textContent = '🚨 INTRUSÃO: ' + latest.target + extra;
    banner.className = 'alarm-banner show critical';
    displayedBannerKind = 'critical';
  } else if (hasLiveAttention) {
    const latest = liveAttentions[liveAttentions.length - 1];
    const extra = liveAttentions.length > 1 ? ' (+' + (liveAttentions.length - 1) + ')' : '';
    msgEl.textContent = '⚠️ ATENÇÃO: ' + latest.target + extra;
    banner.className = 'alarm-banner show attention';
    displayedBannerKind = 'attention';
  } else if (hasStaleCritical || hasStaleAttention) {
    const items = hasStaleCritical ? staleIntrusions : staleAttentions;
    const label = hasStaleCritical ? 'INTRUSÃO' : 'ATENÇÃO';
    const latest = items[items.length - 1];
    const extra = items.length > 1 ? ' (+' + (items.length - 1) + ')' : '';
    msgEl.textContent =
      'Último estado conhecido (' + label + ' — câmera indisponível, sem vídeo ao vivo): ' +
      latest.target + extra;
    banner.className = 'alarm-banner show stale';
    displayedBannerKind = hasStaleCritical ? 'critical' : 'attention';
  } else {
    banner.className = 'alarm-banner';
    displayedBannerKind = null;
  }
}

function acknowledgeAlerts() {
  if (displayedBannerKind === 'critical') {
    acknowledgedCritical = true;
  } else if (displayedBannerKind === 'attention') {
    acknowledgedAttention = true;
  }
  renderAlerts();
}

function handleEvent(ev) {
  const type = ev.kind || ev.event_type || '';
  const cam = ev.camera_id || '';
  const zone = ev.zone_id || ev.zone || '';
  const track = ev.track_id != null ? ev.track_id : '';
  const msg = ev.message || '';
  const ts = (ev.ts || ev.timestamp || new Date().toISOString()).replace('T', ' ').slice(0, 19);
  const alreadySeen = ev.id != null && seenEventIds.has(ev.id);
  if (ev.id != null) seenEventIds.add(ev.id);

  if (ev.is_replay) {
    if (!alreadySeen) addLog(ts, type, msg, cam, track);
    return;
  }

  if (type === 'INTRUSION_START') {
    if (!alreadySeen) {
      intrusions++;
      document.getElementById('s-intrusions').textContent = intrusions;
    }
    activeIntrusions.set(alertKey(cam, zone, track), {
      cam, zone, track, target: formatAlertTarget(track, cam, zone),
    });
    acknowledgedCritical = false;
    renderAlerts();
  } else if (type === 'INTRUSION_END') {
    removeAlert(activeIntrusions, cam, zone, track);
    if (activeIntrusions.size === 0) acknowledgedCritical = false;
    renderAlerts();
  } else if (type === 'ATTENTION_START') {
    activeAttentions.set(alertKey(cam, zone, track), {
      cam, zone, track, target: formatAlertTarget(track, cam, zone),
    });
    acknowledgedAttention = false;
    renderAlerts();
  } else if (type === 'ATTENTION_END') {
    removeAlert(activeAttentions, cam, zone, track);
    if (activeAttentions.size === 0) acknowledgedAttention = false;
    renderAlerts();
  } else if (type === 'OPERATION_START') {
    operationActive = true;
    renderOperationState();
  } else if (type === 'OPERATION_END') {
    operationActive = false;
    activeIntrusions.clear();
    activeAttentions.clear();
    acknowledgedCritical = false;
    acknowledgedAttention = false;
    renderOperationState();
    renderAlerts();
  } else if (type === 'MODEL_UNAVAILABLE') {
    modelAvailable = false;
    renderModelState();
  } else if ((type === 'STREAM_LOST' || type === 'CAMERA_OFFLINE') && cam) {
    const existing = document.getElementById('cam-' + cam);
    updateCamera(cam, {
      online: false,
      has_frame: Boolean(existing && existing.querySelector('img')),
    });
  }

  if (!alreadySeen) addLog(ts, type, msg, cam, track);
}

function updateCamera(camId, {online, has_frame}) {
  let card = document.getElementById('cam-' + camId);
  if (!card) {
    card = document.createElement('div');
    card.className = 'cam-card';
    card.id = 'cam-' + camId;

    const header = document.createElement('div');
    header.className = 'cam-header';
    const title = document.createElement('h3');
    title.textContent = camId;
    const pill = document.createElement('span');
    pill.className = 'cam-pill';
    const tools = document.createElement('div');
    tools.className = 'cam-tools';
    tools.append(pill);
    if (zoneDialog) {
      const edit = document.createElement('button');
      edit.className = 'zone-btn';
      edit.type = 'button';
      edit.textContent = 'Editar zonas';
      edit.setAttribute('aria-label', 'Editar zonas: ' + camId);
      edit.addEventListener('click', () => openZoneEditor(camId));
      tools.append(edit);
    }
    header.append(title, tools);

    const view = document.createElement('div');
    view.className = 'cam-view';
    const overlay = document.createElement('div');
    overlay.className = 'cam-overlay';
    view.appendChild(overlay);

    const status = document.createElement('div');
    status.className = 'cam-status';

    card.append(header, view, status);
    document.getElementById('cameras').appendChild(card);
  }

  const view = card.querySelector('.cam-view');
  const overlay = card.querySelector('.cam-overlay');
  const pill = card.querySelector('.cam-pill');
  const edit = card.querySelector('.zone-btn');
  if (edit) edit.disabled = !online || !has_frame;
  const status = card.querySelector('.cam-status');
  const wasOffline = card.classList.contains('offline');
  cameraOnline.set(camId, Boolean(online));
  let img = view.querySelector('img');

  if (has_frame && !img) {
    img = document.createElement('img');
    img.alt = camId;
    img.dataset.streamEpoch = String(streamEpoch);
    img.onerror = () => {
      if (cameraOnline.get(camId) && sseConnected) {
        setTimeout(() => {
          if (cameraOnline.get(camId) && sseConnected) {
            img.src = '/camera/' + encodeURIComponent(camId) + '/stream?r=' + Date.now();
          }
        }, 1500);
      }
    };
    img.src = '/camera/' + encodeURIComponent(camId) + '/stream';
    view.insertBefore(img, overlay);
  } else if (
    online && has_frame && img &&
    (wasOffline || img.dataset.streamEpoch !== String(streamEpoch))
  ) {
    img.dataset.streamEpoch = String(streamEpoch);
    img.src = '';
    img.src =
      '/camera/' + encodeURIComponent(camId) + '/stream?r=' + Date.now() + '_' + streamEpoch;
  }

  card.classList.toggle('healthy', Boolean(online && has_frame));
  card.classList.toggle('offline', !online);

  if (online && has_frame) {
    pill.className = 'cam-pill ok';
    pill.textContent = 'Saudável';
    status.className = 'cam-status ok';
    status.textContent = '🟢 Vídeo saudável — ao vivo';
    overlay.classList.remove('show');
    overlay.textContent = '';
  } else if (online) {
    pill.className = 'cam-pill warn';
    pill.textContent = 'Aguardando';
    status.className = 'cam-status warn';
    status.textContent = '🟡 Online — aguardando imagem';
    overlay.classList.add('show');
    overlay.textContent = '⏳ Aguardando primeiro frame…';
  } else {
    pill.className = 'cam-pill err';
    pill.textContent = 'Indisponível';
    status.className = 'cam-status err';
    status.textContent = has_frame
      ? '🔴 Câmera indisponível — última imagem congelada'
      : '🔴 Câmera indisponível — sem sinal de vídeo';
    overlay.classList.add('show');
    overlay.textContent = has_frame
      ? '⚠️ Câmera indisponível — última imagem congelada'
      : '📷 Câmera indisponível — sem sinal de vídeo';
  }
  renderAlerts();
}

const zoneDialog = document.getElementById('zone-editor');
const zoneSelect = document.getElementById('zone-select');
const zonePhoto = document.getElementById('zone-photo');
const zoneImage = document.getElementById('zone-image');
const zoneOverlay = document.getElementById('zone-overlay');
const zoneUndo = document.getElementById('zone-undo');
const zoneRedraw = document.getElementById('zone-redraw');
const zoneSave = document.getElementById('zone-save');
const zoneClose = document.getElementById('zone-close');
const zoneMessage = document.getElementById('zone-message');
const zoneOperation = document.getElementById('zone-operation');
const zoneArea = document.getElementById('zone-area');
const zoneConfirm = document.getElementById('zone-confirm');
const maxZonePoints = __MAX_ZONE_POINTS__;
let zoneSession = null;

function showZoneMessage(text, error = false) {
  zoneMessage.textContent = text;
  zoneMessage.classList.toggle('error', error);
}

function polygonArea(points) {
  if (points.length < 3) return 0;
  return Math.abs(points.reduce((sum, p, index) => {
    const q = points[(index + 1) % points.length];
    return sum + p.x * q.y - q.x * p.y;
  }, 0)) / 2;
}

const zoneAreaPercent = new Intl.NumberFormat('pt-BR', {
  style: 'percent', maximumFractionDigits: 4,
});

function renderZoneReview() {
  const {zones, selected, points, ready, saving, dirty} = zoneSession;
  const paused = operationActive === false;
  zoneOperation.textContent = paused
    ? 'Operação pausada · modo de calibração.'
    : 'Pause a operação para editar e salvar. Feche esta janela para acessar o controle.';
  zoneOperation.classList.toggle('error', !paused);
  zoneUndo.disabled = !ready || saving || !paused || !points.length;
  zoneRedraw.disabled = zoneUndo.disabled;
  const canConfirm = ready && paused && dirty && points.length >= 3;
  zoneConfirm.disabled = !canConfirm || saving;
  if (!canConfirm) zoneConfirm.checked = false;
  zoneSave.disabled = zoneConfirm.disabled || !zoneConfirm.checked;
  const zone = zones[selected];
  if (!zone) {
    zoneArea.textContent = '';
    return;
  }
  const oldArea = polygonArea(zone.points);
  const newArea = polygonArea(points);
  const reduced = newArea < oldArea;
  let warning = '';
  if (reduced) {
    warning = zone.level === 'critical'
      ? ' · ATENÇÃO: redução da zona crítica N2!' : ' · Redução de cobertura N1.';
  }
  zoneArea.textContent = 'Área do quadro: atual ' + zoneAreaPercent.format(oldArea) +
    ' → proposta ' + zoneAreaPercent.format(newArea) + warning;
  zoneArea.classList.toggle('error', reduced);
}

function renderZoneEditor() {
  const {zones, selected, points, ready, saving} = zoneSession;
  zoneOverlay.replaceChildren();
  zoneSelect.disabled = !ready || saving;
  renderZoneReview();
  zoneClose.disabled = saving;
  if (!ready) return;

  const width = zoneImage.naturalWidth;
  const height = zoneImage.naturalHeight;
  zoneOverlay.setAttribute('viewBox', '0 0 ' + width + ' ' + height);
  function shape(name, attributes) {
    const element = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    zoneOverlay.append(element);
    return element;
  }
  function draw(zone, vertices, editing) {
    if (!vertices.length) return;
    const color = zone.level === 'attention' ? '#fbbf24' : '#fb7185';
    shape(vertices.length >= 3 ? 'polygon' : 'polyline', {
      points: vertices.map(p => (p.x * width) + ',' + (p.y * height)).join(' '),
      stroke: color, fill: vertices.length >= 3 ? color + '35' : 'none',
      'stroke-width': editing ? 3 : 2, 'vector-effect': 'non-scaling-stroke',
      opacity: editing ? 1 : .7, 'pointer-events': 'none',
    });
    if (editing) vertices.forEach((p, index) => {
      shape('circle', {
        cx: p.x * width, cy: p.y * height, r: Math.max(width, height) * .008,
        fill: color, stroke: '#0f172a', 'stroke-width': 2,
        'vector-effect': 'non-scaling-stroke', 'data-vertex': index,
      });
    });
  }
  zones.forEach((z, i) => { if (i !== selected) draw(z, z.points, false); });
  draw(zones[selected], points, true);
}

async function openZoneEditor(cameraId) {
  const id = encodeURIComponent(cameraId);
  const session = {
    id, zones: [], selected: 0, points: [], ready: false, saving: false, dirty: false,
  };
  zoneSession = session;
  zonePhoto.hidden = true;
  zoneSelect.replaceChildren();
  document.getElementById('zone-camera').textContent = 'Câmera: ' + cameraId;
  showZoneMessage('Carregando imagem e polígonos…');
  renderZoneEditor();
  zoneDialog.showModal();
  try {
    zoneImage.src = '/api/zone-frame/' + id + '?t=' + Date.now();
    const [response] = await Promise.all([
      fetch('/api/zones/' + id, {cache: 'no-store'}),
      zoneImage.decode(),
    ]);
    if (!response.ok) throw new Error();
    const zones = await response.json();
    if (zoneSession !== session) return;
    session.zones = zones.sort((a, b) => a.level.localeCompare(b.level));
    session.zones.forEach((z, i) => {
      const option = document.createElement('option');
      option.value = i;
      const level = z.level === 'attention' ? 'N1' : 'N2';
      option.textContent = z.label.startsWith(level) ? z.label : level + ' · ' + z.label;
      zoneSelect.add(option);
    });
    session.points = session.zones[0].points.slice();
    session.ready = true;
    zonePhoto.hidden = false;
    showZoneMessage('');
    renderZoneEditor();
  } catch {
    if (zoneSession === session) {
      showZoneMessage('Não foi possível carregar a câmera. Tente abrir novamente.', true);
    }
  }
}

function discardZoneChanges() {
  return !zoneSession.dirty || window.confirm('Descartar as alterações não salvas nesta zona?');
}

function closeZoneEditor() {
  if (!zoneSession || zoneSession.saving || !discardZoneChanges()) return;
  zoneDialog.close();
  zoneSession = null;
}

function setZonePoints(points) {
  zoneConfirm.checked = false;
  zoneSession.points = points;
  zoneSession.dirty = true;
  showZoneMessage(points.length + ' vértice(s) · alterações não salvas');
  renderZoneEditor();
}

function zonePointerPoint(event) {
  const rect = zoneOverlay.getBoundingClientRect();
  const normalized = (pos, start, size) => Math.max(0, Math.min(1, (pos - start) / size));
  return {
    x: normalized(event.clientX, rect.left, rect.width),
    y: normalized(event.clientY, rect.top, rect.height),
  };
}

zoneSelect?.addEventListener('change', () => {
  if (!discardZoneChanges()) {
    zoneSelect.value = zoneSession.selected;
    return;
  }
  zoneSession.selected = Number(zoneSelect.value);
  zoneSession.points = zoneSession.zones[zoneSession.selected].points.slice();
  zoneSession.dirty = false;
  showZoneMessage('');
  renderZoneEditor();
});
zoneOverlay?.addEventListener('pointerdown', (event) => {
  if (operationActive !== false || !zoneSession.ready || zoneSession.saving ||
      !event.isPrimary || event.button !== 0) return;
  const vertex = event.target.getAttribute('data-vertex');
  if (vertex !== null) {
    zoneSession.drag = Number(vertex);
    zoneOverlay.setPointerCapture(event.pointerId);
  } else if (zoneSession.points.length < maxZonePoints) {
    setZonePoints([...zoneSession.points, zonePointerPoint(event)]);
  } else {
    showZoneMessage('Limite de ' + maxZonePoints + ' vértices por polígono.', true);
  }
});
zoneOverlay?.addEventListener('pointermove', (event) => {
  if (operationActive !== false || !zoneSession ||
      zoneSession.drag === undefined || !event.isPrimary) return;
  const points = zoneSession.points.slice();
  points[zoneSession.drag] = zonePointerPoint(event);
  setZonePoints(points);
});
zoneOverlay?.addEventListener('lostpointercapture', () => {
  if (zoneSession) delete zoneSession.drag;
});
zoneUndo?.addEventListener('click', () => setZonePoints(zoneSession.points.slice(0, -1)));
zoneRedraw?.addEventListener('click', () => setZonePoints([]));
zoneClose?.addEventListener('click', closeZoneEditor);
zoneDialog?.addEventListener('cancel', (event) => { event.preventDefault(); closeZoneEditor(); });
zoneConfirm?.addEventListener('change', renderZoneReview);
zoneSave?.addEventListener('click', async () => {
  if (operationActive !== false || !zoneConfirm.checked) return;
  const session = zoneSession;
  const zone = session.zones[session.selected];
  session.saving = true;
  showZoneMessage('Salvando zona…');
  renderZoneEditor();
  try {
    const response = await fetch('/api/zones/' + session.id, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Dashboard-Token': CONTROL_TOKEN},
      body: JSON.stringify({
        zone_id: zone.zone_id, points: session.points, previous_points: zone.points, confirm: true,
      }),
    });
    if (!response.ok) {
      if (response.status === 409 &&
          response.headers.get('Content-Type')?.startsWith('application/json')) {
        const {current} = await response.json();
        session.zones[session.selected] = current;
        zoneConfirm.checked = false;
        showZoneMessage('A zona foi alterada. Revise a área atual e confirme novamente.', true);
        return;
      }
      const message = [400, 409].includes(response.status)
        ? await response.text() : 'Não foi possível salvar.';
      showZoneMessage(message, true);
      return;
    }
    session.zones[session.selected] = await response.json();
    session.dirty = false;
    showZoneMessage('Zona salva e aplicada a esta câmera.');
  } catch {
    showZoneMessage('Não foi possível salvar a zona. Verifique a conexão e tente novamente.', true);
  } finally {
    session.saving = false;
    renderZoneEditor();
  }
});

function textSpan(className, text) {
  const span = document.createElement('span');
  span.className = className;
  span.textContent = text;
  return span;
}

function addLog(ts, type, msg, cam, track) {
  const list = document.getElementById('log-list');
  const div = document.createElement('div');
  div.className = 'log-item';
  if (/^[A-Z_]+$/.test(type)) div.classList.add(type);
  if (type === 'ZONE_CALIBRATION') {
    const audit = JSON.parse(msg);
    msg = audit.zone_id + ' · Área do quadro: ' + zoneAreaPercent.format(audit.old_area) +
      ' → ' + zoneAreaPercent.format(audit.new_area);
    if (audit.status === 'not_applied') msg += ' · Não aplicada (falha de gravação).';
    if (audit.status === 'pending') msg += ' · Resultado não confirmado.';
  }
  div.append(
    textSpan('time', ts),
    textSpan('badge', type),
    textSpan('msg', (cam ? '[' + cam + '] ' : '') + (track !== '' ? '#' + track + ' ' : '') + msg),
  );
  list.insertBefore(div, list.firstChild);
  while (list.children.length > MAX_LOG) list.removeChild(list.lastChild);
}

function syncActiveAlerts(alerts) {
  const nextIntrusions = new Map();
  const nextAttentions = new Map();
  for (const a of alerts) {
    const cam = a.camera_id || '';
    const zone = a.zone_id || '';
    const track = a.track_id != null ? a.track_id : '';
    const entry = {cam, zone, track, target: formatAlertTarget(track, cam, zone)};
    if (a.kind === 'INTRUSION_START') {
      nextIntrusions.set(alertKey(cam, zone, track), entry);
    } else if (a.kind === 'ATTENTION_START') {
      nextAttentions.set(alertKey(cam, zone, track), entry);
    }
  }
  let hasNewIntrusion = false;
  for (const k of nextIntrusions.keys()) {
    if (!activeIntrusions.has(k)) hasNewIntrusion = true;
  }
  let hasNewAttention = false;
  for (const k of nextAttentions.keys()) {
    if (!activeAttentions.has(k)) hasNewAttention = true;
  }
  activeIntrusions.clear();
  for (const [k, v] of nextIntrusions.entries()) activeIntrusions.set(k, v);
  activeAttentions.clear();
  for (const [k, v] of nextAttentions.entries()) activeAttentions.set(k, v);
  if (activeIntrusions.size === 0 || hasNewIntrusion) acknowledgedCritical = false;
  if (activeAttentions.size === 0 || hasNewAttention) acknowledgedAttention = false;
  renderAlerts();
}

function updateStats() {
  const uptime = Math.floor((Date.now() - startTime) / 1000);
  const h = Math.floor(uptime / 3600);
  const m = Math.floor((uptime % 3600) / 60);
  const s = uptime % 60;
  document.getElementById('s-uptime').textContent =
    (h ? h + 'h ' : '') + (m ? m + 'm ' : '') + s + 's';
  if (statsInFlight) return;
  statsInFlight = true;
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), 4000) : null;
  fetch('/api/summary', ctrl ? {signal: ctrl.signal} : undefined).then(r => r.json()).then(d => {
    const i = d.by_kind && d.by_kind['INTRUSION_START'];
    if (i !== undefined) {
      intrusions = i;
      document.getElementById('s-intrusions').textContent = i;
    }
    document.getElementById('status').textContent =
      'Atualizado ' + new Date().toLocaleTimeString('pt-BR');
    if (!sseWasDisconnected) {
      d.cameras.forEach(id => updateCamera(id, d.camera_status[id]));
      document.getElementById('s-cameras').textContent = d.cameras_online;
    }
    if (typeof d.uptime_s === 'number') {
      startTime = Date.now() - Math.max(0, Math.floor(d.uptime_s * 1000));
      const up = Math.max(0, Math.floor(d.uptime_s));
      const uh = Math.floor(up / 3600);
      const um = Math.floor((up % 3600) / 60);
      const us = up % 60;
      document.getElementById('s-uptime').textContent =
        (uh ? uh + 'h ' : '') + (um ? um + 'm ' : '') + us + 's';
    }
    if (typeof d.model_available === 'boolean') {
      modelAvailable = d.model_available;
      renderModelState();
    }
    if (typeof d.operation_active === 'boolean') {
      operationActive = d.operation_active;
      operationToggleable = d.operation_toggleable === true;
      renderOperationState();
    }
    if (Array.isArray(d.active_alerts)) {
      syncActiveAlerts(d.active_alerts);
    }
  }).catch(() => {
    document.getElementById('status').textContent = 'Servidor indisponível';
  }).finally(() => {
    if (timer) clearTimeout(timer);
    statsInFlight = false;
  });
}

document.getElementById('alarm-ack').addEventListener('click', acknowledgeAlerts);
document.getElementById('op-toggle').addEventListener('click', toggleOperation);
connectSSE();
setInterval(updateStats, 5000);
updateStats();
</script>
</body>
</html>""".replace("__MAX_ZONE_POINTS__", str(MAX_ZONE_POINTS))
)
_ZONE_DIALOG_START = _HTML.index('<dialog class="zone-dialog"')
_ZONE_DIALOG_END = _HTML.index("</dialog>", _ZONE_DIALOG_START) + len("</dialog>")
_HTML_READ_ONLY = _HTML[:_ZONE_DIALOG_START] + _HTML[_ZONE_DIALOG_END:]


# ---------------------------------------------------------------------------
# Estado compartilhado de frames (thread-safe)
# ---------------------------------------------------------------------------

MJPEG_IDLE_TIMEOUT = 1.0
MJPEG_PART_HEADERS = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"


class FrameStore:
    """Armazena o último frame JPEG de cada câmera para MJPEG streaming."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._frames: dict[str, tuple[int, bytes]] = {}
        self._published_at: dict[str, float] = {}
        self._viewers: set[socket.socket] = set()
        self._closed = False

    def put(self, camera_id: str, jpeg_bytes: bytes) -> None:
        now = time.monotonic()
        with self._changed:
            version = self._frames.get(camera_id, (0, b""))[0] + 1
            self._frames[camera_id] = (version, jpeg_bytes)
            self._published_at[camera_id] = now
            self._changed.notify_all()

    def last_published_at(self, camera_id: str) -> float | None:
        with self._changed:
            return self._published_at.get(camera_id)

    def wait_for_frame(self, camera_id: str, version: int) -> tuple[int, bytes] | None:
        def ready() -> bool:
            return self._closed or self._frames.get(camera_id, (0, b""))[0] > version

        with self._changed:
            if self._changed.wait_for(ready, timeout=MJPEG_IDLE_TIMEOUT) and not self._closed:
                return self._frames[camera_id]
            return None

    @property
    def closed(self) -> bool:
        with self._changed:
            return self._closed

    @contextmanager
    def viewer(self, connection: socket.socket) -> Iterator[None]:
        with self._changed:
            if self._closed:
                raise OSError("MJPEG stream closed")
            self._viewers.add(connection)
        try:
            yield
        finally:
            with self._changed:
                self._viewers.discard(connection)

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            viewers = tuple(self._viewers)
        for connection in viewers:
            with suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)

    def get(self, camera_id: str) -> bytes | None:
        with self._changed:
            entry = self._frames.get(camera_id)
            return entry[1] if entry is not None else None

    def cameras(self) -> list[str]:
        with self._changed:
            return list(self._frames.keys())
# ---------------------------------------------------------------------------
# SSE — lista de filas de clientes
# ---------------------------------------------------------------------------

class LiveEvent(TypedDict):
    kind: str
    message: str
    id: NotRequired[int | None]
    ts: NotRequired[str]
    severity: NotRequired[str]
    camera_id: NotRequired[str | None]
    track_id: NotRequired[int | None]
    zone_id: NotRequired[str | None]


class SSEBroker:
    """Distribui eventos SSE para todos os clientes conectados."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[queue.Queue[tuple[int | None, bytes]]] = []

    def subscribe(self) -> queue.Queue[tuple[int | None, bytes]]:
        q: queue.Queue[tuple[int | None, bytes]] = queue.Queue(maxsize=100)
        with self._lock:
            self._clients.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[tuple[int | None, bytes]]) -> None:
        with self._lock, suppress(ValueError):
            self._clients.remove(q)

    def publish(self, event_dict: LiveEvent) -> None:
        data = json.dumps(event_dict, ensure_ascii=False, default=str)
        msg = (event_dict.get("id"), f"event: event\ndata: {data}\n\n".encode())
        with self._lock:
            dead = []
            for q in self._clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.remove(q)

    def ping(self) -> None:
        msg = (None, b"event: ping\ndata: {}\n\n")
        with self._lock:
            for q in self._clients:
                with suppress(queue.Full):
                    q.put_nowait(msg)

    def wake_all(self) -> None:
        """Acorda clientes SSE imediatamente (ex.: encerramento do servidor)."""
        with self._lock:
            for q in self._clients:
                with suppress(queue.Full):
                    q.put_nowait((None, b""))

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)


# Singleton global
sse_broker = SSEBroker()


# ---------------------------------------------------------------------------
# Handler HTTP
# ---------------------------------------------------------------------------

MAX_PAGE_SIZE = 500
MAX_POST_BODY = 256
MAX_ZONE_POST_BODY = 8192
_ZONE_PATH = "/api/zones/"
_ZONE_FRAME_PATH = "/api/zone-frame/"
MAX_SSE_CLIENTS = 32
REQUEST_TIMEOUT_S = 5.0
_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1"})
_JPEG_MAGIC = b"\xff\xd8\xff"


class _Handler(BaseHTTPRequestHandler):
    store: EventStore
    cfg: DashboardConfig
    artifacts_dir: Path
    frames: FrameStore
    camera_healths: Mapping[str, CameraHealth]
    health_cfg: HealthConfig
    get_operation_active: Callable[[], bool] | None = None
    set_operation_active: Callable[[bool], bool] | None = None
    get_active_alerts: Callable[[], list[dict[str, object]]] | None = None
    get_model_available: Callable[[], bool] | None = None
    zone_editor: ZoneEditor | None = None
    zone_frame: Callable[[str], bytes | None] | None = None
    started_at: float = 0.0
    sse_stop: threading.Event | None = None
    mutations_closed: threading.Event | None = None
    mutations_lock: threading.Lock | None = None
    control_token: str = ""
    track_handler: Callable[[], Iterator[None]] | None = None
    timeout = REQUEST_TIMEOUT_S

    def handle(self) -> None:
        if self.track_handler is not None:
            with self.track_handler():
                super().handle()
        else:
            super().handle()

    def log_message(self, fmt: str, *args: object) -> None:
        pass  # Suprime logs do stdlib para não poluir o structlog

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = dict(urllib.parse.parse_qsl(parsed.query))

        try:
            if not self._host_allowed():
                self._send(403, b"Forbidden host", "text/plain")
            elif path == "/" or path == "":
                html = _HTML_READ_ONLY if self.zone_editor is None else _HTML
                self._send_html(html.replace("__CONTROL_TOKEN__", self.control_token))
            elif path == "/api/summary":
                data = self.store.summary()
                camera_status = self._camera_status()
                data["cameras"] = list(camera_status)
                data["camera_status"] = camera_status
                data["cameras_online"] = sum(cam["online"] for cam in camera_status.values())
                if self.get_operation_active is not None:
                    data["operation_active"] = bool(self.get_operation_active())
                    data["operation_toggleable"] = self.set_operation_active is not None
                if self.get_active_alerts is not None:
                    data["active_alerts"] = list(self.get_active_alerts())
                if self.get_model_available is not None:
                    data["model_available"] = bool(self.get_model_available())
                if self.zone_editor is not None:
                    data["zone_editor"] = True
                if self.started_at > 0:
                    data["uptime_s"] = max(0.0, time.monotonic() - self.started_at)
                self._send_json(data)
            elif path == "/api/events":
                result = self.store.query(
                    kind=params.get("kind"),
                    severity=params.get("severity"),
                    camera_id=params.get("camera_id"),
                    zone_id=params.get("zone_id"),
                    page=max(1, self._int_param(params, "page", 1)),
                    page_size=min(
                        MAX_PAGE_SIZE,
                        max(1, self._int_param(params, "page_size", self.cfg.page_size)),
                    ),
                )
                self._send_json(result)
            elif path == "/api/export.csv":
                csv_data = self.store.export_csv(kind=params.get("kind"))
                self._send(200, csv_data.encode(), "text/csv; charset=utf-8",
                           headers={"Content-Disposition": "attachment; filename=events.csv"})
            elif path.startswith(_ZONE_PATH):
                camera_id = urllib.parse.unquote(path[len(_ZONE_PATH):])
                if self.zone_editor is None or not self.zone_editor.has_camera(camera_id):
                    self._send(404, b"Not found", "text/plain")
                else:
                    self._send_json(self.zone_editor.get(camera_id))
            elif path.startswith(_ZONE_FRAME_PATH):
                camera_id = urllib.parse.unquote(path[len(_ZONE_FRAME_PATH):])
                jpeg = None
                if (self.zone_editor is not None and self.zone_editor.has_camera(camera_id)
                        and self.zone_frame is not None):
                    jpeg = self.zone_frame(camera_id)
                if jpeg is None:
                    self._send(404, b"Not found", "text/plain")
                else:
                    self._send(200, jpeg, "image/jpeg", headers={"Cache-Control": "no-store"})
            elif path.startswith("/snapshots/"):
                fname = urllib.parse.unquote(path[len("/snapshots/"):])
                self._serve_snapshot(fname)
            elif path.startswith("/camera/") and path.endswith("/stream"):
                # /camera/<camera_id>/stream  →  MJPEG
                parts = path.strip("/").split("/")
                if len(parts) == 3:
                    self._stream_mjpeg(urllib.parse.unquote(parts[1]))
                else:
                    self._send(404, b"Not found", "text/plain")
            elif path == "/events/stream":
                self._stream_sse()
            else:
                self._send(404, b"Not found", "text/plain")
        except Exception as exc:
            log.exception("dashboard_handler_error", path=path, error=str(exc))
            with suppress(Exception):
                self._send(500, b"Internal server error", "text/plain")

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        zone_update = path.startswith(_ZONE_PATH)
        try:
            if (self.sse_stop is not None and self.sse_stop.is_set()) or (
                self.mutations_closed is not None and self.mutations_closed.is_set()
            ):
                self._send(503, b"Server shutting down", "text/plain")
                return
            if not self._host_allowed():
                self._send(403, b"Forbidden host", "text/plain")
                return
            if path != "/api/operation" and not zone_update:
                self._send(404, b"Not found", "text/plain")
                return
            if zone_update and self.zone_editor is None:
                self._send(404, b"Not found", "text/plain")
                return
            if not self._same_origin_post():
                self._send(403, b"Forbidden origin", "text/plain")
                return
            if zone_update:
                camera_id = urllib.parse.unquote(path[len(_ZONE_PATH):])
                if self.zone_editor is None or not self.zone_editor.has_camera(camera_id):
                    self._send(404, b"Not found", "text/plain")
                    return
            elif self.set_operation_active is None:
                self._send(409, b"Operation control unavailable", "text/plain")
                return
            payload = self._read_json_body(MAX_ZONE_POST_BODY if zone_update else MAX_POST_BODY)
            if not isinstance(payload, dict) or (
                not zone_update and not isinstance(payload.get("active"), bool)
            ):
                self._send(400, b"Invalid payload", "text/plain")
                return
            with self.mutations_lock if self.mutations_lock is not None else nullcontext():
                if (self.sse_stop is not None and self.sse_stop.is_set()) or (
                    self.mutations_closed is not None and self.mutations_closed.is_set()
                ):
                    self._send(503, b"Server shutting down", "text/plain")
                    return
                if zone_update:
                    assert self.zone_editor is not None
                    if self.get_operation_active is None or self.get_operation_active():
                        self._send(
                            409, "Pause a operação antes de calibrar.".encode(),
                            "text/plain; charset=utf-8",
                        )
                        return
                    if payload.pop("confirm", None) is not True:
                        self._send(
                            400, "Confirme a mudança de cobertura.".encode(),
                            "text/plain; charset=utf-8",
                        )
                        return
                    previous_points = payload.pop("previous_points", None)
                    if not isinstance(previous_points, list):
                        self._send(400, b"Missing previous_points", "text/plain")
                        return
                    try:
                        result = self.zone_editor.save(
                            camera_id, payload, expected_points=previous_points,
                            audit_change=self._audit_zone_calibration,
                        )
                    except ZoneConflict as exc:
                        self._send_json({"current": exc.current.model_dump()}, status=409)
                        return
                    except ValueError as exc:
                        self._send(400, str(exc).encode(), "text/plain; charset=utf-8")
                        return
                else:
                    assert self.set_operation_active is not None
                    try:
                        active = bool(self.set_operation_active(payload["active"]))
                        result = {"operation_active": active}
                    except RuntimeError:
                        self._send(503, b"Server shutting down", "text/plain")
                        return
            self._send_json(result)
        except TimeoutError:
            with suppress(Exception):
                self._send(408, b"Request timeout", "text/plain")
        except Exception as exc:
            log.exception("dashboard_handler_error", path=path, error=str(exc))
            with suppress(Exception):
                self._send(500, b"Internal server error", "text/plain")

    @contextmanager
    def _audit_zone_calibration(self, old: ZoneConfig, new: ZoneConfig) -> Iterator[None]:
        details = {
            "zone_id": new.zone_id,
            "old_points": [p.model_dump() for p in old.points],
            "new_points": [p.model_dump() for p in new.points],
            "old_area": ZoneEditor.area(old),
            "new_area": ZoneEditor.area(new),
            "status": "pending",
        }
        event = SafetyEvent(
            kind=EventKind.ZONE_CALIBRATION, severity=Severity.INFO,
            camera_id=new.camera_id, track_id=None, zone_id=new.zone_id,
            message=json.dumps(details, separators=(",", ":")),
        )
        event_id = self.store.save(event)
        try:
            yield
        except Exception as exc:
            details["status"] = "not_applied"
            self._finish_zone_audit(event_id, event, details)
            with suppress(Exception):
                log.warning("zone_calibration_failed", audit_id=event_id, error=str(exc),
                            camera_id=new.camera_id, **details)
            raise
        else:
            details["status"] = "applied"
            self._finish_zone_audit(event_id, event, details)
            with suppress(Exception):
                log.info("zone_calibrated", camera_id=new.camera_id, **details)

    def _finish_zone_audit(self, event_id: int, event: SafetyEvent, details: dict) -> None:
        message = json.dumps(details, separators=(",", ":"))
        try:
            self.store.update_calibration_message(event_id, message)
        except Exception as exc:
            message = event.message
            with suppress(Exception):
                log.warning("zone_calibration_status_error", audit_id=event_id, error=str(exc))
        with suppress(Exception):
            sse_broker.publish({
                "id": event_id, "kind": event.kind.value, "severity": event.severity.value,
                "ts": datetime.fromtimestamp(event.timestamp, tz=timezone.utc).isoformat(),
                "camera_id": event.camera_id, "zone_id": event.zone_id, "message": message,
            })

    def _same_origin_post(self) -> bool:
        """Exige JSON, Fetch Metadata same-origin, Origin igual ao Host:porta e token."""
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return False
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch != "same-origin":
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return False
        try:
            parsed_origin = urllib.parse.urlsplit(origin)
            origin_port = parsed_origin.port
            parsed_host = urllib.parse.urlsplit(f"//{self.headers.get('Host', '')}")
            host_port = parsed_host.port
        except ValueError:
            return False
        server_port = self.server.server_address[1]
        if (
            parsed_origin.scheme != "http"
            or parsed_origin.path
            or parsed_origin.query
            or parsed_origin.fragment
        ):
            return False
        if not parsed_host.hostname or parsed_origin.hostname != parsed_host.hostname:
            return False
        if (origin_port or 80) != server_port or (host_port or 80) != server_port:
            return False
        token = (self.headers.get("X-Dashboard-Token") or "").strip()
        return bool(self.control_token) and secrets.compare_digest(token, self.control_token)

    def _read_json_body(self, max_length: int) -> object | None:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return None
        try:
            length = int(raw_len)
        except ValueError:
            return None
        if length <= 0 or length > max_length:
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _host_allowed(self) -> bool:
        """Aceita só Host local, bloqueando DNS rebinding contra o bind em loopback."""
        try:
            hostname = urllib.parse.urlsplit(f"//{self.headers.get('Host', '')}").hostname
        except ValueError:
            return False
        return hostname in _LOOPBACK_HOSTNAMES or hostname == self.cfg.host

    def _camera_status(self) -> dict[str, dict[str, bool]]:
        now = time.monotonic()
        camera_status = {}
        for camera_id, health in self.camera_healths.items():
            last_frame_ts = health.last_frame_ts
            published_ts = self.frames.last_published_at(camera_id)
            has_frame = published_ts is not None
            if has_frame:
                capture_fresh = (
                    health.online
                    and last_frame_ts > 0
                    and now - last_frame_ts <= self.health_cfg.camera_timeout_s
                )
                published_fresh = now - published_ts <= self.health_cfg.camera_timeout_s
                online = capture_fresh and published_fresh
            else:
                online = (
                    health.online
                    and last_frame_ts > 0
                    and (
                        now - last_frame_ts <= self.health_cfg.camera_timeout_s
                        or health.online_since > 0
                    )
                )
            camera_status[camera_id] = {
                "online": online,
                "has_frame": has_frame,
            }
        return camera_status

    def _stream_mjpeg(self, camera_id: str) -> None:
        """Envia apenas novas versões do frame mais recente."""
        self.close_connection = True
        with suppress(OSError), self.frames.viewer(self.connection):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            version = 0
            while not self.frames.closed:
                frame = self.frames.wait_for_frame(camera_id, version)
                if frame is None:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        break
                    continue
                if version == 0:
                    self.wfile.write(MJPEG_PART_HEADERS)
                version, jpeg = frame
                # O Chromium exibe o frame ao receber os cabeçalhos da próxima parte.
                self.wfile.write(jpeg + b"\r\n" + MJPEG_PART_HEADERS)

    def _stream_sse(self) -> None:
        """Envia eventos em tempo real via Server-Sent Events."""
        if sse_broker.client_count() >= MAX_SSE_CLIENTS:
            self._send(503, b"Too many SSE clients", "text/plain")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        q = sse_broker.subscribe()
        try:
            try:
                recent = self.store.query(page=1, page_size=200).get("items", [])
            except Exception:
                recent = []

            replayed_ids = set()
            for item in reversed(recent):
                data = json.dumps({**item, "is_replay": True}, ensure_ascii=False, default=str)
                self.wfile.write(f"event: event\ndata: {data}\n\n".encode())
                replayed_ids.add(item["id"])
            self.wfile.flush()

            while not (self.sse_stop is not None and self.sse_stop.is_set()):
                try:
                    event_id, msg = q.get(timeout=15.0)
                except queue.Empty:
                    event_id, msg = None, b"event: ping\ndata: {}\n\n"
                if not msg:
                    if self.sse_stop is not None and self.sse_stop.is_set():
                        break
                    continue
                if event_id not in replayed_ids:
                    self.wfile.write(msg)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            sse_broker.unsubscribe(q)

    @staticmethod
    def _int_param(params: dict, name: str, default: int) -> int:
        try:
            return int(params.get(name, default))
        except (TypeError, ValueError):
            return default

    def _serve_snapshot(self, fname: str) -> None:
        """Serve só snapshots JPEG gravados pelo alarme e registrados em um evento."""
        root = self.artifacts_dir / SNAPSHOT_DIRNAME
        target = root / fname
        if (
            not SNAPSHOT_NAME_RE.fullmatch(fname)
            or not self.store.has_snapshot(fname)
            or target.is_symlink()
            or not target.is_file()
            or root.is_symlink()
            or target.resolve().parent != self.artifacts_dir.resolve() / SNAPSHOT_DIRNAME
        ):
            log.warning("snapshot_rejected", requested=fname)
            self._send_snapshot_not_found()
            return
        body = target.read_bytes()
        if not body.startswith(_JPEG_MAGIC):
            log.warning("snapshot_rejected", requested=fname)
            self._send_snapshot_not_found()
            return
        self._send(200, body, "image/jpeg")

    def _send_snapshot_not_found(self) -> None:
        accept = (self.headers.get("Accept") or "").lower()
        if "text/html" in accept:
            html = (
                "<!DOCTYPE html><html lang=\"pt-BR\"><head><meta charset=\"utf-8\">"
                "<title>Evidência indisponível — Munck Safety</title>"
                "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;"
                "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}"
                ".box{background:#1e293b;border:1px solid #334155;border-radius:.5rem;"
                "padding:1.5rem 2rem;max-width:460px}h1{font-size:1.1rem;margin:0 0 .5rem}"
                "p{color:#cbd5e1;font-size:.9rem;margin:0 0 1rem;line-height:1.4}"
                "a{color:#93c5fd;font-weight:600;text-decoration:none}</style></head><body>"
                "<div class=\"box\"><h1>Evidência indisponível</h1>"
                "<p>A imagem de evidência solicitada não está disponível (pode ter sido removida "
                "ou expirada pela política de retenção).</p>"
                "<a href=\"/\">← Voltar ao painel</a></div></body></html>"
            )
            self._send_html(html, status=404)
            return
        self._send(404, "Evidência não encontrada".encode(), "text/plain; charset=utf-8")

    def _send_html(self, html: str, *, status: int = 200) -> None:
        self._send(
            status, html.encode(), "text/html; charset=utf-8",
            headers={
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "frame-ancestors 'none'",
            },
        )

    def _send_json(self, data: object, *, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, default=str).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------------------
# Servidor
# ---------------------------------------------------------------------------

class _DashboardHTTPServer(ThreadingHTTPServer):
    request_queue_size = 64
    allow_reuse_address = True


class DashboardServer:
    """Servidor HTTP do dashboard rodando em thread daemon."""

    def __init__(
        self,
        store: EventStore,
        cfg: DashboardConfig,
        artifacts_dir: str = "artifacts",
        *,
        camera_healths: Mapping[str, CameraHealth] | None = None,
        health_cfg: HealthConfig | None = None,
        get_operation_active: Callable[[], bool] | None = None,
        set_operation_active: Callable[[bool], bool] | None = None,
        get_active_alerts: Callable[[], list[dict[str, object]]] | None = None,
        get_model_available: Callable[[], bool] | None = None,
        zone_editor: ZoneEditor | None = None,
        zone_frame: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self._store = store
        self._cfg = cfg
        self._artifacts = Path(artifacts_dir)
        self._frames = FrameStore()
        self._camera_healths = camera_healths if camera_healths is not None else {}
        self._health_cfg = health_cfg if health_cfg is not None else HealthConfig()
        self._get_operation_active = get_operation_active
        self._set_operation_active = set_operation_active
        self._get_active_alerts = get_active_alerts
        self._get_model_available = get_model_available
        self._zone_editor = zone_editor if cfg.zone_editor_enabled else None
        self._zone_frame = zone_frame if cfg.zone_editor_enabled else None
        self._control_token = secrets.token_urlsafe(24)
        self._sse_stop = threading.Event()
        self._mutations_closed = threading.Event()
        self._mutations_lock = threading.Lock()
        self._handlers_cond = threading.Condition()
        self._active_handlers = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._ping_thread: threading.Thread | None = None

    @contextmanager
    def _track_handler(self) -> Iterator[None]:
        with self._handlers_cond:
            self._active_handlers += 1
        try:
            yield
        finally:
            with self._handlers_cond:
                self._active_handlers -= 1
                if self._active_handlers == 0:
                    self._handlers_cond.notify_all()

    def start(self) -> None:
        get_op = self._get_operation_active
        set_op = self._set_operation_active
        get_alerts = self._get_active_alerts
        get_model = self._get_model_available
        get_zone_frame = self._zone_frame
        started_ts = time.monotonic()
        self._sse_stop = threading.Event()
        self._mutations_closed = threading.Event()
        stop_event = self._sse_stop
        mutations_closed_event = self._mutations_closed
        mutations_lock_obj = self._mutations_lock
        token = self._control_token
        tracker = self._track_handler

        class Handler(_Handler):
            store = self._store
            cfg = self._cfg
            artifacts_dir = self._artifacts
            frames = self._frames
            camera_healths = self._camera_healths
            health_cfg = self._health_cfg
            get_operation_active = None if get_op is None else staticmethod(get_op)
            set_operation_active = None if set_op is None else staticmethod(set_op)
            get_active_alerts = None if get_alerts is None else staticmethod(get_alerts)
            get_model_available = None if get_model is None else staticmethod(get_model)
            zone_editor = self._zone_editor
            zone_frame = None if get_zone_frame is None else staticmethod(get_zone_frame)
            started_at = started_ts
            sse_stop = stop_event
            mutations_closed = mutations_closed_event
            mutations_lock = mutations_lock_obj
            control_token = token
            track_handler = staticmethod(tracker)

        self._server = _DashboardHTTPServer((self._cfg.host, self._cfg.port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="dashboard-http",
            daemon=True,
        )
        self._thread.start()

        # Thread de ping SSE a cada 10s para manter conexões vivas
        self._ping_thread = threading.Thread(
            target=self._sse_ping_loop,
            args=(stop_event,),
            name="sse-ping",
            daemon=True,
        )
        self._ping_thread.start()

        host, port = self._server.server_address[:2]
        log.info("dashboard_started", host=host, port=port, url=f"http://{host}:{port}")

    def _sse_ping_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.wait(10.0):
            sse_broker.ping()

    def push_event(self, event_dict: LiveEvent) -> None:
        """Pusha evento para todos os clientes SSE conectados."""
        sse_broker.publish(event_dict)

    def push_frame(self, camera_id: str, jpeg_bytes: bytes) -> None:
        """Atualiza o frame JPEG de uma câmera para MJPEG streaming."""
        self._frames.put(camera_id, jpeg_bytes)

    def begin_shutdown(self) -> None:
        """Bloqueia mutações HTTP imediatamente antes de encerrar câmeras e motor."""
        with self._mutations_lock:
            self._mutations_closed.set()

    def stop(self) -> None:
        self.begin_shutdown()
        self._sse_stop.set()
        if self._server:
            sse_broker.wake_all()
            self._frames.close()
            if self._thread is not None and self._thread.is_alive():
                self._server.shutdown()
            self._server.server_close()
            self._server = None
            self._frames = FrameStore()
        if self._thread:
            if self._thread.ident is not None:
                self._thread.join(timeout=5.0)
            self._thread = None
        if self._ping_thread:
            if self._ping_thread.ident is not None:
                self._ping_thread.join(timeout=5.0)
            self._ping_thread = None
        with self._handlers_cond:
            deadline = time.monotonic() + REQUEST_TIMEOUT_S + 1.0
            while self._active_handlers > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._handlers_cond.wait(timeout=remaining)
        log.info("dashboard_stopped")

(() => {
  "use strict";

  let currentCheck = null;
  let lastInputMode = "Texto";
  let isRecording = false;
  let recognition = null;
  let finalTranscriptBuffer = "";

  const $ = (id) => document.getElementById(id);

  // =========================================================================
  // Utilidades seguras (sem innerHTML inseguro, sem alert())
  // =========================================================================
  function showToast(message, type = "info") {
    const region = $("toastRegion");
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = message;
    region.appendChild(el);
    window.setTimeout(() => el.remove(), 4500);
  }

  function formatBRL(value) {
    return new Intl.NumberFormat("pt-BR", {
      style: "currency",
      currency: "BRL",
    }).format(Number(value) || 0);
  }

  function safeHttpUrl(url) {
    try {
      const parsed = new URL(url);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") {
        return parsed.toString();
      }
    } catch (_) {
      return null;
    }
    return null;
  }

  function verdictClassName(verdict) {
    switch (verdict) {
      case "Verdade":
        return "verdict-verdade";
      case "Impreciso":
        return "verdict-impreciso";
      case "Falso":
        return "verdict-falso";
      default:
        return "verdict-nao-verificavel";
    }
  }

  // =========================================================================
  // Tabs
  // =========================================================================
  function activateTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const isTarget = btn.dataset.tab === tabId;
      btn.classList.toggle("active", isTarget);
      btn.setAttribute("aria-selected", String(isTarget));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === tabId);
    });
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activateTab(btn.dataset.tab);
      if (btn.dataset.tab === "panel-history") {
        loadHistory();
      }
    });
  });

  // =========================================================================
  // Health Check do Backend (SQLite + DuckDB + CGU)
  // =========================================================================
  async function loadHealth() {
    const badge = $("healthStatus");
    const text = $("healthStatusText");
    try {
      const resp = await fetch("/api/v1/health");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      badge.classList.add("online");
      badge.classList.remove("offline");
      const duckdbText = data.duckdb.ready
        ? `DuckDB (${data.duckdb.available_years.join(",")})`
        : "DuckDB (sem Parquet)";
      const cguText = data.cgu_api_key_configured ? "CGU OK" : "CGU sem chave";
      const sttInfo = data.transcription || {};
      const sttText = sttInfo.ready
        ? `Áudio (${sttInfo.gemini_ready ? "Gemini" : "Whisper"})`
        : "Áudio sem chave";
      text.textContent = `Backend Online • SQLite (${data.sqlite.audit_trail_rows}) • ${duckdbText} • ${cguText} • ${sttText}`;
    } catch (err) {
      badge.classList.add("offline");
      badge.classList.remove("online");
      text.textContent = "Backend indisponível";
    }
  }

  // =========================================================================
  // Web Speech API (corrigida: acumula finalTranscript + interim sem apagar)
  // =========================================================================
  function initSpeechRecognition() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) return null;

    const rec = new SpeechRecognition();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = "pt-BR";

    rec.onstart = () => {
      isRecording = true;
      finalTranscriptBuffer = $("claimInput").value.trim();
      if (finalTranscriptBuffer) finalTranscriptBuffer += " ";
      updateRecordingUI(true);
    };

    rec.onresult = (event) => {
      let interim = "";
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const chunk = event.results[i][0].transcript;
        if (event.results[i].isFinal) {
          finalTranscriptBuffer += `${chunk.trim()} `;
        } else {
          interim += chunk;
        }
      }
      $("claimInput").value = (finalTranscriptBuffer + interim).trim();
      lastInputMode = "Áudio (Microfone)";
    };

    rec.onerror = (event) => {
      if (event.error === "not-allowed") {
        showToast("Permissão de microfone negada no navegador.", "error");
      } else {
        showToast(`Reconhecimento de voz encerrado (${event.error}).`, "info");
      }
      stopRecording();
    };

    rec.onend = () => stopRecording();
    return rec;
  }

  function updateRecordingUI(active) {
    $("micStatus").classList.toggle("hidden", !active);
    $("btnVoice").classList.toggle("btn-recording", active);
    $("micBtnText").textContent = active ? "Parar Gravação" : "Ouvir / Falar (Microfone)";
  }

  function stopRecording() {
    isRecording = false;
    updateRecordingUI(false);
  }

  $("btnVoice").addEventListener("click", () => {
    if (!recognition) {
      recognition = initSpeechRecognition();
      if (!recognition) {
        showToast("Web Speech API indisponível neste navegador (use Chrome ou Edge).", "error");
        return;
      }
    }
    if (isRecording) {
      recognition.stop();
      stopRecording();
    } else {
      try {
        recognition.start();
      } catch (err) {
        showToast("Não foi possível iniciar o microfone.", "error");
      }
    }
  });

  $("claimInput").addEventListener("input", () => {
    if (!isRecording) {
      lastInputMode = "Texto";
    }
  });

  // Chips de exemplo
  document.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("claimInput").value = btn.dataset.example || "";
      lastInputMode = "Texto";
      $("claimInput").focus();
    });
  });

  // Upload real de arquivo de áudio -> POST /api/v1/transcribe (Gemini / Whisper)
  $("audioFileInput").addEventListener("change", async (event) => {
    const input = event.target;
    const file = input.files && input.files[0];
    if (!file) return;

    const uploadText = $("audioUploadText");
    const origLabel = uploadText.textContent;
    uploadText.textContent = "Transcrevendo áudio...";
    $("btnCheck").disabled = true;

    const formData = new FormData();
    formData.append("file", file);
    formData.append("language", "pt-BR");

    try {
      const resp = await fetch("/api/v1/transcribe", {
        method: "POST",
        body: formData,
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      $("claimInput").value = data.transcript;
      lastInputMode = "Arquivo Áudio";
      showToast(
        `Áudio transcrito via ${data.provider} (${data.model}) em ${data.latency_ms} ms | SHA-256: ${data.sha256_audio.slice(0, 12)}...`,
        "success"
      );
      $("claimInput").focus();
    } catch (err) {
      showToast(`Transcrição indisponível: ${err.message}`, "error");
    } finally {
      uploadText.textContent = origLabel;
      $("btnCheck").disabled = false;
      input.value = "";
    }
  });

  // Limpar
  $("btnClear").addEventListener("click", () => {
    if (isRecording && recognition) recognition.stop();
    stopRecording();
    finalTranscriptBuffer = "";
    $("claimInput").value = "";
    $("audioFileInput").value = "";
    $("optSiafi").value = "";
    $("optAno").value = "";
    $("optUf").value = "";
    $("resultCard").classList.add("hidden");
    currentCheck = null;
    lastInputMode = "Texto";
    $("claimInput").focus();
  });

  // =========================================================================
  // Renderização segura do resultado (zero innerHTML com dados externos)
  // =========================================================================
  function renderCheckResult(data) {
    currentCheck = data;

    const badge = $("badgeStatus");
    badge.textContent = data.classificacao;
    badge.className = `verdict-badge ${verdictClassName(data.classificacao)}`;

    $("badgeReliability").textContent = data.rotulo_confiabilidade;
    $("metaOrigin").textContent = data.trilha_auditoria.origem_dado;
    $("metaLatency").textContent = `${data.trilha_auditoria.latencia_ms} ms`;

    $("inputTypeBadge").textContent = data.input_mode;
    $("auditedText").textContent = `"${data.declaracao_original}"`;
    $("officialParam").textContent = data.parametro_oficial;

    // Estágios orçamentários
    const grid = $("gridAccounting");
    if (data.estagios_orcamento) {
      grid.classList.remove("hidden");
      $("valDotacao").textContent = formatBRL(data.estagios_orcamento.dotacao_atualizada);
      $("valEmpenhado").textContent = formatBRL(data.estagios_orcamento.empenhado);
      $("valLiquidado").textContent = formatBRL(data.estagios_orcamento.liquidado);
      $("valPago").textContent = formatBRL(data.estagios_orcamento.pago);
    } else {
      grid.classList.add("hidden");
    }

    // Síntese técnica
    const summaryList = $("techSummaryList");
    summaryList.replaceChildren();
    (data.sintese_tecnica || []).forEach((line) => {
      const li = document.createElement("li");
      li.textContent = line;
      summaryList.appendChild(li);
    });

    // Fontes oficiais com validação de URL
    const sourcesContainer = $("sourceLinksContainer");
    sourcesContainer.replaceChildren();
    (data.fontes_oficiais || []).forEach((src) => {
      const validUrl = safeHttpUrl(src.url);
      const item = document.createElement("div");
      item.className = "source-item";

      const left = document.createElement("div");
      if (validUrl) {
        const a = document.createElement("a");
        a.href = validUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = src.nome;
        left.appendChild(a);
      } else {
        const strong = document.createElement("strong");
        strong.textContent = src.nome;
        left.appendChild(strong);
      }

      const desc = document.createElement("p");
      desc.textContent = src.descricao;
      left.appendChild(desc);
      item.appendChild(left);

      if (validUrl) {
        const cta = document.createElement("a");
        cta.href = validUrl;
        cta.target = "_blank";
        cta.rel = "noopener noreferrer";
        cta.className = "btn btn-secondary";
        cta.textContent = "Abrir Fonte";
        item.appendChild(cta);
      }

      sourcesContainer.appendChild(item);
    });

    // Trilha criptográfica SHA-256
    const t = data.trilha_auditoria;
    $("trailAuditId").textContent = t.audit_id;
    $("trailEndpoint").textContent = t.endpoint_consultado || "-";
    $("trailTimestamp").textContent = t.timestamp_consulta_utc;
    $("trailHttpStatus").textContent = String(t.codigo_status_http);
    $("trailSha256").textContent = t.sha256_payload_bruto || "(sem payload HTTP)";
    $("trailAgency").textContent = t.orgao_emissor;

    $("rawPayloadPre").textContent =
      data.dados_brutos_governamentais !== null && data.dados_brutos_governamentais !== undefined
        ? JSON.stringify(data.dados_brutos_governamentais, null, 2)
        : "Nenhum payload bruto governamental retornado para esta consulta.";

    $("resultCard").classList.remove("hidden");
  }

  // =========================================================================
  // Envio real ao Backend FastAPI (/api/v1/check)
  // =========================================================================
  $("checkForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (isRecording && recognition) {
      recognition.stop();
      stopRecording();
    }

    const claim = $("claimInput").value.trim();
    if (claim.length < 3) {
      showToast("Digite ou dite uma declaração com pelo menos 3 caracteres.", "error");
      return;
    }

    const body = { claim, input_mode: lastInputMode };
    const siafi = $("optSiafi").value.trim();
    const ano = $("optAno").value.trim();
    const uf = $("optUf").value.trim().toUpperCase();
    if (siafi) body.codigo_orgao_siafi = siafi;
    if (ano) body.ano = Number(ano);
    if (uf) body.uf = uf;

    $("btnCheck").disabled = true;
    $("resultCard").classList.add("hidden");
    $("loadingBox").classList.remove("hidden");

    try {
      const resp = await fetch("/api/v1/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await resp.json();
      if (!resp.ok) {
        const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
        throw new Error(detail || `Erro HTTP ${resp.status}`);
      }
      renderCheckResult(data);
      loadHealth();
      loadHistory(false);
    } catch (err) {
      showToast(`Falha na auditoria: ${err.message}`, "error");
    } finally {
      $("loadingBox").classList.add("hidden");
      $("btnCheck").disabled = false;
    }
  });

  // Atalho Ctrl+Enter
  $("claimInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      $("checkForm").requestSubmit();
    }
  });

  // =========================================================================
  // Exportação e Compartilhamento seguro
  // =========================================================================
  function buildShareText() {
    if (!currentCheck) return "";
    const d = currentCheck;
    const link = d.fontes_oficiais?.[0]?.url || "https://portaldatransparencia.gov.br/";
    const lines = [
      `AUDITORIA OFICIAL — verificaDaBase`,
      `Declaração: "${d.declaracao_original}"`,
      `Classificação: [ ${d.classificacao.toUpperCase()} ]`,
      `Confiabilidade: ${d.rotulo_confiabilidade}`,
      `Parâmetro Oficial: ${d.parametro_oficial}`,
      `Base Primária: ${d.base_primaria}`,
      `SHA-256 Bruto: ${d.trilha_auditoria.sha256_payload_bruto || "N/A"}`,
      `Fonte Oficial: ${link}`,
    ];
    return lines.join("\n");
  }

  $("btnCopy").addEventListener("click", async () => {
    const text = buildShareText();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      showToast("Checagem copiada para a área de transferência.", "success");
    } catch (_) {
      showToast("Não foi possível copiar automaticamente.", "error");
    }
  });

  $("btnWhatsApp").addEventListener("click", () => {
    const text = buildShareText();
    if (!text) return;
    window.open(
      `https://api.whatsapp.com/send?text=${encodeURIComponent(text)}`,
      "_blank",
      "noopener,noreferrer"
    );
  });

  $("btnTelegram").addEventListener("click", () => {
    const text = buildShareText();
    if (!text || !currentCheck) return;
    const link = currentCheck.fontes_oficiais?.[0]?.url || "https://portaldatransparencia.gov.br/";
    window.open(
      `https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent(text)}`,
      "_blank",
      "noopener,noreferrer"
    );
  });

  $("btnEmail").addEventListener("click", () => {
    const text = buildShareText();
    if (!text || !currentCheck) return;
    const subject = `[verificaDaBase] Auditoria: ${currentCheck.classificacao}`;
    window.location.href = `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(text)}`;
  });

  // =========================================================================
  // Calculadora Contábil (POST /api/v1/budget/audit)
  // =========================================================================
  $("btnBudgetSample").addEventListener("click", () => {
    $("bAlegado").value = "8000000000";
    $("bDotacao").value = "8200000000";
    $("bEmpenhado").value = "7950000000";
    $("bLiquidado").value = "3100000000";
    $("bPago").value = "2850000000";
  });

  $("budgetForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      alegado_valor: Number($("bAlegado").value),
      dotacao: Number($("bDotacao").value),
      empenhado: Number($("bEmpenhado").value),
      liquidado: Number($("bLiquidado").value),
      pago: Number($("bPago").value),
    };
    try {
      const resp = await fetch("/api/v1/budget/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);

      const badge = $("budgetBadge");
      badge.textContent = data.classificacao;
      badge.className = `verdict-badge ${verdictClassName(data.classificacao)}`;
      $("budgetDiff").textContent =
        data.desvio_relativo_pago_pct !== null
          ? `Desvio vs. Pago: ${data.desvio_relativo_pago_pct}%`
          : "Pago = R$ 0,00";
      $("budgetAnalysis").textContent = data.analise_tecnica;
      $("budgetResult").classList.remove("hidden");
    } catch (err) {
      showToast(`Erro na auditoria contábil: ${err.message}`, "error");
    }
  });

  // =========================================================================
  // Histórico persistido no SQLite (/api/v1/history e /api/v1/audit/{id})
  // =========================================================================
  async function loadHistory(renderList = true) {
    try {
      const resp = await fetch("/api/v1/history?limit=25");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const items = await resp.json();
      $("historyCount").textContent = String(items.length);

      if (!renderList) return;

      const list = $("historyList");
      list.replaceChildren();
      if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "muted-text";
        empty.textContent = "Nenhuma auditoria registrada ainda no banco SQLite.";
        list.appendChild(empty);
        return;
      }

      items.forEach((item) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "history-item";

        const top = document.createElement("div");
        top.className = "history-top";

        const badge = document.createElement("span");
        badge.className = `verdict-badge ${verdictClassName(item.classificacao)}`;
        badge.style.fontSize = "0.75rem";
        badge.style.padding = "2px 8px";
        badge.textContent = item.classificacao;

        const meta = document.createElement("span");
        meta.className = "history-meta";
        meta.textContent = `${item.origem_dado} • ${item.latencia_ms} ms • ${item.created_at_utc}`;

        top.appendChild(badge);
        top.appendChild(meta);

        const claim = document.createElement("p");
        claim.className = "history-claim";
        claim.textContent = item.claim_text;

        const hash = document.createElement("span");
        hash.className = "history-meta";
        hash.textContent = `ID: ${item.audit_id} | SHA-256: ${item.sha256_payload_bruto || "N/A"}`;

        btn.appendChild(top);
        btn.appendChild(claim);
        btn.appendChild(hash);

        btn.addEventListener("click", () => openAuditDetail(item.audit_id));
        list.appendChild(btn);
      });
    } catch (err) {
      if (renderList) showToast(`Erro ao carregar histórico: ${err.message}`, "error");
    }
  }

  async function openAuditDetail(auditId) {
    try {
      const resp = await fetch(`/api/v1/audit/${encodeURIComponent(auditId)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const rec = await resp.json();
      renderCheckResult({
        audit_id: rec.id,
        declaracao_original: rec.claim_text,
        input_mode: rec.input_mode,
        dominio: rec.domain,
        classificacao: rec.verdict,
        nivel_confiabilidade: rec.reliability_level,
        rotulo_confiabilidade: rec.reliability_label,
        parametro_oficial: rec.official_parameter,
        base_primaria: rec.primary_base,
        orgao_governamental: rec.government_agency,
        sintese_tecnica: rec.summary,
        estagios_orcamento: rec.budget_stages,
        fontes_oficiais: rec.sources,
        trilha_auditoria: {
          audit_id: rec.id,
          endpoint_consultado: rec.endpoint,
          parametros_requisicao: rec.request_params,
          timestamp_consulta_utc: rec.created_at_utc,
          sha256_payload_bruto: rec.raw_sha256,
          codigo_status_http: rec.http_status,
          orgao_emissor: rec.government_agency,
          origem_dado: rec.cache_origin,
          latencia_ms: rec.latency_ms,
          versao_motor: rec.engine_version,
        },
        dados_brutos_governamentais: rec.raw_payload,
      });
      activateTab("panel-check");
      showToast("Registro histórico reaberto a partir do SQLite.", "info");
    } catch (err) {
      showToast(`Erro ao abrir auditoria: ${err.message}`, "error");
    }
  }

  $("btnRefreshHistory").addEventListener("click", () => loadHistory(true));

  // Inicialização
  loadHealth();
  loadHistory(false);
})();

"use strict";

const $ = (selector, parent = document) => parent.querySelector(selector);
const receptionForm = $("#reception-form");
const workForm = $("#work-form");
const salesQuoteForm = $("#sales-quote-form");
const quoteProductDialog = $("#quote-product-dialog");
const orderStageForm = $("#order-stage-form");
const searchForm = $("#order-search");
const certificateForm = $("#certificate-form");
const fiscalTransactionFilters = $("#fiscal-transaction-filters");
const productForm = $("#product-form");
const itemForm = $("#sale-item-form");
const saleForm = $("#sale-form");
const saleCreatedDialog = $("#sale-created-dialog");
const sellerForm = $("#seller-form");
const commissionPaymentForm = $("#commission-payment");
const commissionReceivableForm = $("#commission-receivable");
const commissionImportForm = $("#commission-import");
const commissionVoidForm = $("#commission-void-form");
const commissionVoidDialog = $("#commission-void");
const commissionSettleDialog = $("#commission-settle-dialog");
const commissionSettleForm = $("#commission-settle-form");
const labelForm = $("#label-form");
const labelDialog = $("#label-dialog");
const draftReviewDialog = $("#order-draft-review");
const draftReviewForm = $("#order-draft-review-form");
const orderDraftDialog = $("#order-draft-dialog");
const cart = new Map();
const money = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const time = new Intl.DateTimeFormat("pt-BR", {
  dateStyle: "short", timeStyle: "short", timeZone: "America/Sao_Paulo",
});
const pageSize = document.createElement("style");
document.head.append(pageSize);

let config;
let routeVersion = 0;
let createdSaleId = null;
let newOrder;
let activeOrder;
let orderEditVersion = 0;
let savedOrderEditVersion = 0;
let savingOrder = false;
let activeProduct;
let labelOrder;
let sendingLabel = false;
let products = [];
let activeSeller;
let activeCommissionEntry;
let closingCommission;
let orderDraft;
let orderDraftReview;
let salesQuote;
let salesQuoteKey;
let salesQuoteDirty = false;
let salesQuoteEdits = 0;
let quoteProducts = [];
let pickQuoteProduct;
let receptionKey = requestKey();
let saleKey = requestKey();
let commissionPaymentKey = requestKey();
let commissionReceivableKey = requestKey();

function requestKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0")).join("");
}

function node(tag, text, classes) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (classes) element.className = classes;
  return element;
}

function button(text, action) {
  const element = node("button", text, "secondary");
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function link(text, href) {
  const element = node("a", text, "button secondary");
  element.href = href;
  return element;
}

function price(cents) {
  return money.format(cents / 100);
}

function orderNumber(id) {
  return String(id).padStart(5, "0");
}

function dateText(value) {
  return value.split("-").reverse().join("/");
}

function today() {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "America/Sao_Paulo" }).format(new Date());
}

function values(form) {
  return Object.fromEntries(new FormData(form));
}

async function api(path, method = "GET", body) {
  const options = { method };
  if (body instanceof File) {
    options.headers = { "Content-Type": "application/xml" };
    options.body = body;
  } else if (body) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api" + path, options);
  if (response.status === 401) location.replace("/login");
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error);
    error.status = response.status;
    throw error;
  }
  return result;
}

function readFiscalCodes(form, data) {
  const skip = new Set(["tax_profile", "origem", "gtin", "unidade_comercial", "cest"]);
  const codes = {};
  for (const field of form.querySelectorAll(".fiscal-codes input")) {
    if (skip.has(field.name)) continue;
    codes[field.name] = data[field.name];
    delete data[field.name];
  }
  return codes;
}

function fillFiscalCodes(form, codes) {
  const skip = new Set(["tax_profile", "origem", "gtin", "unidade_comercial", "cest"]);
  for (const field of form.querySelectorAll(".fiscal-codes input")) {
    if (skip.has(field.name)) continue;
    field.value = codes?.[field.name] ?? "";
  }
  form.querySelectorAll("details.fiscal-panel").forEach((panel) => { panel.open = false; });
}

function formatCep(raw) {
  const digits = String(raw || "").replace(/\D/g, "").slice(0, 8);
  return digits.length > 5 ? digits.slice(0, 5) + "-" + digits.slice(5) : digits;
}

function cepDigits(raw) {
  return String(raw || "").replace(/\D/g, "").slice(0, 8);
}

function createCepController({ cepInput, statusEl, fields, fetchCep, resolveIbge, onResolved, debounceMs = 200, setTimeoutFn = setTimeout, clearTimeoutFn = clearTimeout }) {
  let timer = null;
  let controller = null;
  let requestSeq = 0;
  let lastResolved = "";

  function setStatus(text = "", kind = "") {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.classList.toggle("ok", kind === "ok");
    statusEl.classList.toggle("error", kind === "error");
  }

  function cancelPending() {
    if (timer !== null) {
      clearTimeoutFn(timer);
      timer = null;
    }
    if (controller) {
      controller.abort();
      controller = null;
    }
  }

  function applyResult(data) {
    if (data.logradouro && fields.street) fields.street.value = data.logradouro;
    if (data.bairro && fields.district) fields.district.value = data.bairro;
    if (data.municipio && fields.city) fields.city.value = data.municipio;
    if (data.uf && fields.uf) fields.uf.value = data.uf;
    if (data.ibge && fields.ibge) fields.ibge.value = data.ibge;
    const summary = [data.municipio, data.uf].filter(Boolean).join("/");
    setStatus(summary ? summary + " identificado" : "Endereço preenchido", "ok");
    if (typeof onResolved === "function") onResolved(data);
    if (data.logradouro && fields.number) fields.number.focus();
    else if (!data.logradouro && fields.street) fields.street.focus();
  }

  function handleInput() {
    const formatted = formatCep(cepInput.value);
    if (cepInput.value !== formatted) cepInput.value = formatted;
    const digits = cepDigits(formatted);
    cancelPending();
    if (digits.length < 8) {
      lastResolved = "";
      setStatus("");
      return;
    }
    if (digits === lastResolved) return;
    const seq = ++requestSeq;
    setStatus("Buscando endereço…");
    timer = setTimeoutFn(async () => {
      timer = null;
      const currentController = typeof AbortController === "function" ? new AbortController() : null;
      controller = currentController;
      try {
        const data = await fetchCep(digits, currentController?.signal);
        if (seq !== requestSeq || cepDigits(cepInput.value) !== digits) return;
        lastResolved = digits;
        applyResult(data);
      } catch (error) {
        if (error?.name === "AbortError" || seq !== requestSeq) return;
        setStatus(error?.message || "Sem conexão. Preencha o endereço manualmente.", "error");
      } finally {
        if (controller === currentController) controller = null;
      }
    }, debounceMs);
  }

  async function tryOfflineIbge() {
    if (!resolveIbge || !fields.uf || !fields.city || !fields.ibge) return;
    const uf = String(fields.uf.value || "").trim().toUpperCase();
    const city = String(fields.city.value || "").trim();
    if (uf.length !== 2 || city.length < 2) return;
    const seq = ++requestSeq;
    try {
      const data = await resolveIbge(uf, city);
      if (seq !== requestSeq || !data?.ibge) return;
      fields.ibge.value = data.ibge;
      if (data.municipio && fields.city) fields.city.value = data.municipio;
      setStatus(data.municipio + "/" + data.uf + " identificado offline", "ok");
    } catch {
      // Mantem o que o usuario digitou sem travar o formulario.
    }
  }

  function reset(cepValue = "") {
    cancelPending();
    ++requestSeq;
    lastResolved = cepDigits(cepValue).length === 8 ? cepDigits(cepValue) : "";
    setStatus("");
    if (cepValue !== undefined && cepInput) cepInput.value = formatCep(cepValue);
  }

  cepInput.addEventListener("paste", (event) => {
    const pasted = event.clipboardData?.getData("text");
    if (!pasted) return;
    event.preventDefault();
    cepInput.value = formatCep(pasted);
    handleInput();
  });
  cepInput.addEventListener("input", handleInput);
  if (fields.uf) fields.uf.addEventListener("blur", () => { fields.uf.value = fields.uf.value.trim().toUpperCase(); void tryOfflineIbge(); });
  if (fields.city) fields.city.addEventListener("blur", () => { void tryOfflineIbge(); });

  return { reset, handleInput, tryOfflineIbge, cancelPending };
}

async function fetchCepApi(digits, signal) {
  const response = await fetch("/api/cep/" + digits, { signal });
  if (response.status === 401) location.replace("/login");
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.error || "Não foi possível consultar o CEP agora.");
  }
  return result;
}

async function resolveIbgeApi(uf, municipio) {
  const query = new URLSearchParams({ uf, municipio });
  const response = await fetch("/api/ibge/resolver?" + query);
  if (response.status === 401) {
    location.replace("/login");
    return null;
  }
  if (!response.ok) return null;
  return response.json();
}

function attachCepLookup(form, mapping, onResolved) {
  const cepInput = form.elements.namedItem(mapping.cep);
  const statusEl = $("[data-cep-status]", cepInput.closest("label") || form);
  const fields = Object.fromEntries(
    Object.entries(mapping)
      .filter(([key]) => key !== "cep")
      .map(([key, name]) => [key, form.elements.namedItem(name)])
  );
  return createCepController({
    cepInput,
    statusEl,
    fields,
    fetchCep: fetchCepApi,
    resolveIbge: resolveIbgeApi,
    onResolved,
  });
}

function populateTaxProfileSelect() {
  const select = productForm.elements.tax_profile;
  if (!select) return;
  const current = select.value;
  select.replaceChildren(new Option("Selecione um perfil", ""));
  for (const profile of config?.tax_profiles || []) {
    if (profile.tipo === "servico") continue;
    select.add(new Option(profile.nome, profile.id));
  }
  if ([...select.options].some((opt) => opt.value === current)) select.value = current;
}

function syncNfe55DestIe(form) {
  const hasIe = form.elements.dest_ind_ie.value === "1";
  const wrapper = $("[data-nfe55-ie]", form);
  if (wrapper) wrapper.hidden = !hasIe;
  form.elements.dest_ie.required = hasIe;
  if (!hasIe) form.elements.dest_ie.value = "";
}

function syncNfe55AutoFields(form) {
  const uf = String(form.elements.dest_uf.value || "").trim().toUpperCase();
  const issuerUf = config?.issuer_uf || "MG";
  if (uf.length === 2 && !form.elements.operation.dataset.manual) {
    form.elements.operation.value = uf === issuerUf ? "1" : "2";
  }
  const docDigits = String(form.elements.dest_doc.value || "").replace(/\D/g, "");
  const indIe = form.elements.dest_ind_ie.value;
  if (!form.elements.final_consumer.dataset.manual) {
    if (docDigits.length === 11 || indIe === "9") form.elements.final_consumer.value = "1";
    else if (docDigits.length === 14 && indIe === "1") form.elements.final_consumer.value = "0";
  }
}

let customerCep;
let fiscalIssuerCep;
let nfe55Cep;

function renderFiscalDocuments(form, documents) {
  const path = form.dataset.path;
  const labels = { "55": "NF-e", "65": "NFC-e", NFSe: "NFS-e" };
  renderTable($(".fiscal-list", form), ["Documento", "Ambiente", "Arquivos"], documents.map((entry) => {
    const endpoint = path + "/" + entry.id;
    const actions = node("div", undefined, "fiscal-file-actions");
    const download = node("a", "Baixar XML", "button secondary");
    download.href = "/api" + endpoint;
    const remove = button("Desvincular", async () => {
      const submit = $("button[type=submit]", form);
      if (submit.disabled) return;
      if (!confirm("Remover a cópia do XML deste registro? A nota seguirá disponível no emissor.")) return;
      remove.disabled = true;
      submit.disabled = true;
      try {
        const updated = await api(endpoint, "DELETE");
        if (form.dataset.path === path) {
          renderFiscalDocuments(form, updated);
          notice(form, "XML desvinculado.");
        }
        refreshFiscalTransactions();
      } catch (error) {
        if (form.dataset.path === path) notice(form, error.message, true);
      } finally {
        remove.disabled = false;
        submit.disabled = false;
      }
    });
    actions.append(download);
    if (["55", "65"].includes(entry.model) && path.startsWith("/sales/")) {
      actions.append(button(entry.model === "65" ? "Baixar cupom em PDF" : entry.issued ? "Baixar DANFE A4" : "DANFE A4 do XML vinculado", async (event) => {
        const control = event.currentTarget;
        control.disabled = true;
        try {
          await downloadSaleDanfe(endpoint, entry.key, entry.model);
        } catch (error) {
          if (form.dataset.path === path) notice(form, error.message, true);
        } finally {
          control.disabled = false;
        }
      }));
    }
    if (!entry.issued) actions.append(remove);
    const label = node("span", labels[entry.model] + " nº " + entry.number);
    if (entry.model === "55" && !entry.issued && path.startsWith("/sales/")) {
      label.append(node("small", "Autorização informada no XML", "commission-note"));
    }
    return [label, entry.environment === "1" ? "Produção" : "Homologação", actions];
  }), "Nenhum XML vinculado.");
}

async function downloadSaleDanfe(endpoint, key, model = "55") {
  const response = await fetch("/api" + endpoint + "/danfe");
  if (response.status === 401) location.replace("/login");
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw new Error(problem.error || "Não foi possível baixar o DANFE. Tente pelo histórico da venda.");
  }
  const url = URL.createObjectURL(await response.blob());
  const file = document.createElement("a");
  file.href = url;
  file.download = key + (model === "65" ? "-nfce.pdf" : "-nfe.pdf");
  document.body.append(file);
  file.click();
  file.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function openFiscalDocuments(form, path, documents) {
  const available = Array.isArray(documents);
  form.reset();
  form.dataset.path = path;
  form.closest("details").open = false;
  $(".actions", form).hidden = !available;
  if (available) {
    notice(form);
    renderFiscalDocuments(form, documents);
  } else {
    $(".fiscal-list", form).replaceChildren();
    notice(form, "Reinicie o servidor da loja com a versão atual para consultar e vincular XMLs.");
  }
}

function displayEmission(form, info) {
  const environment = info?.environment === "1" ? "Produção" : "Homologação";
  const state = info?.state || "configurar";
  form.dataset.state = state;
  form.dataset.environment = info?.environment || "";
  $(".issue-status", form).textContent = [info?.environment ? environment : "", info?.message ||
    (state === "configurar" ? "Reinicie o servidor com a versão de emissão fiscal." : "")].filter(Boolean).join(" · ");
  $("button[type=submit]", form).disabled = !["nova", "rejeitada", "ausente"].includes(state);
  $("[data-consult]", form).hidden = !["pendente", "ausente"].includes(state);
}

function displaySaleNfe55(form, info) {
  form.hidden = !info;
  form.dataset.environment = info?.environment || "";
  form.dataset.state = info?.state || "";
  const environment = info?.environment === "1" ? "Produção" : "Homologação";
  const message = info?.message || "Confira o destinatário e a operação antes de emitir.";
  $(".issue-status", form).textContent = info?.environment ? environment + " · " + message : message;
  const canUpload = info?.state === "nova";
  const canConsult = ["pendente", "ausente"].includes(info?.state);
  $("[data-nfe55-native]", form).hidden = !canUpload;
  $("[data-nfe55-native]", form).disabled = !canUpload;
  $("[data-nfe55-upload]", form).hidden = !canUpload;
  $("[data-nfe55-consult]", form).hidden = !canConsult;
  form.elements.xml.disabled = !canUpload;
}

async function transmitSaleNfe55(form, action) {
  if (form.dataset.busy || !form.dataset.environment) return;
  const path = form.dataset.path;
  const request = saleDetailRequest;
  const environment = form.dataset.environment;
  const xml = form.elements.xml.files[0];
  const native = action === "montar";
  const payload = native ? values(form) : xml;
  if (native) delete payload.xml;
  if (action === "emitir") {
    if (!xml?.size || xml.size > 1000000) {
      notice(form, "Selecione o XML assinado da NF-e 55, de até 1 MB.", true);
      return;
    }
    const target = environment === "1" ? "PRODUÇÃO, com validade fiscal" : "homologação";
    if (!confirm("Transmitir " + xml.name + " como NF-e 55 da venda " + path.split("/")[2] +
        ", no valor de " + form.dataset.total + ", em " + target + "?")) return;
  }
  if (native) {
    const target = environment === "1" ? "PRODUÇÃO, com validade fiscal" : "homologação";
    if (!confirm("Emitir NF-e 55 para " + payload.dest_name + " pela venda " + path.split("/")[2] +
        ", no valor de " + form.dataset.total + ", em " + target + "?")) return;
  }
  const current = () => request === saleDetailRequest && $("#sale-dialog").open;
  const controls = form.querySelectorAll("button");
  form.dataset.busy = "yes";
  controls.forEach(control => control.disabled = true);
  notice(form, "Aguardando retorno da SEFAZ…");
  try {
    const result = await api(path + "/nfe55/" + action + "?ambiente=" + environment, "POST",
      action === "consultar" ? undefined : payload);
    refreshFiscalTransactions();
    if (!current()) return;
    displaySaleNfe55(form, {...result, environment});
    renderFiscalDocuments($("#sale-fiscal-form"), result.documents);
    if (result.state === "autorizada") {
      form.reset();
      displayEmission($("#sale-issue"), {state: "vinculada", environment, message: "Esta venda já tem uma NF-e."});
      const entry = result.documents.find(entry => entry.id === result.document_id);
      if (entry && !result.pdf_error) {
        notice(form, "NF-e autorizada. Preparando o download do DANFE A4…");
        await downloadSaleDanfe(path + "/" + entry.id, entry.key);
        if (current()) notice(form, "NF-e autorizada. O DANFE A4 também está no histórico da venda.");
      } else {
        notice(form, result.pdf_error || "NF-e autorizada. Confira os arquivos no histórico da venda.", Boolean(result.pdf_error));
      }
    } else if (["pendente", "ausente"].includes(result.state)) {
      displayEmission($("#sale-issue"), {state: "nfe55_pendente", environment,
        message: "Consulte o envio da NF-e 55 antes de emitir uma NFC-e."});
      notice(form);
    } else {
      if ($("#sale-issue").dataset.state === "nfe55_pendente") {
        displayEmission($("#sale-issue"), {state: "configurar", environment,
          message: "Reabra a venda para atualizar a situação da NFC-e."});
      }
      notice(form, result.message, true);
    }
  } catch (error) {
    if (current()) notice(form, error.message, true);
  } finally {
    form.dataset.busy = "";
    controls.forEach(control => control.disabled = false);
  }
}

function renderFiscalConfiguration(config) {
  const { certificate, issuer } = config;
  $("#fiscal-issuer").textContent = issuer.razao_social || "—";
  $("#fiscal-cnpj").textContent = issuer.cnpj || "—";
  $("#fiscal-environment").textContent = {
    producao: "Valendo (SEFAZ Produção)",
    homologacao: "Modo de teste (Homologação)",
  }[config.environment] || "—";
  const banner = $("#fiscal-homologation-banner");
  if (banner) banner.hidden = config.environment !== "homologacao";
  $("#certificate-expiry").textContent = certificate.expires_at ? time.format(new Date(certificate.expires_at)) : "—";
  const status = $("#certificate-status");
  status.textContent = certificate.message;
  status.classList.toggle("error", !["vencendo", "valido"].includes(certificate.state));
  status.classList.toggle("fiscal-expiring", certificate.state === "vencendo");
  $("#fiscal-setup-actions").hidden = !config.can_edit;
  const help = $("#certificate-upload-help");
  help.hidden = config.can_upload;
  help.textContent = config.local ? (config.can_edit ? "Salve o emitente em Configurar emissão para liberar o envio do certificado."
    : "O administrador precisa cadastrar o emitente para liberar o envio do certificado.")
    : "Para trocar o certificado, abra o sistema no próprio computador que executa a loja.";
  certificateForm.hidden = !config.can_upload;
  $("fieldset", certificateForm).disabled = !config.can_upload;
}

let fiscalPendingRequest = 0;

async function loadPendingFiscalProducts(version) {
  const section = $("#fiscal-pending-products");
  const summary = $("#fiscal-pending-summary");
  const table = $("#fiscal-pending-table");
  const safeBtn = $("#fiscal-apply-safe-defaults");
  if (!section) return;
  const request = ++fiscalPendingRequest;
  notice(section);
  try {
    const result = await api("/fiscal/produtos-pendentes");
    if (version !== routeVersion || request !== fiscalPendingRequest) return;
    const list = result.pendentes || [];
    if (!list.length) {
      summary.textContent = result.total_produtos
        ? "Todos os " + result.total_produtos + " produto(s) do catálogo estão prontos para emissão."
        : "Nenhum produto cadastrado no catálogo.";
      table.replaceChildren();
      safeBtn.hidden = true;
      return;
    }
    summary.textContent = list.length + " de " + result.total_produtos + " produto(s) ainda têm dados fiscais pendentes.";
    safeBtn.hidden = !list.some((item) => item.safe_defaults_available);
    renderTable(table, ["Produto", "Pendências", "Ação"], list.map((item) => [
      item.name + " · " + item.sku,
      item.missing.join(", "),
      link("Editar", "#produtos/" + item.id),
    ]));
  } catch (error) {
    if (version === routeVersion && request === fiscalPendingRequest) {
      summary.textContent = "Não foi possível verificar pendências.";
      notice(section, error.message, true);
    }
  }
}

let fiscalRequest = 0;

async function loadFiscalConfiguration(version) {
  const request = ++fiscalRequest;
  $("fieldset", certificateForm).disabled = true;
  const config = await api("/fiscal/certificado");
  if (version === routeVersion && request === fiscalRequest) renderFiscalConfiguration(config);
}

let fiscalTransactionRequest = 0;
let fiscalTransactionPage = 1;
let fiscalTransactionQuery = {};

async function loadFiscalTransactions(page = fiscalTransactionPage, filters = fiscalTransactionQuery) {
  const section = $("#fiscal-transactions");
  const version = routeVersion;
  const request = ++fiscalTransactionRequest;
  const query = new URLSearchParams(filters);
  query.set("page", page);
  const previous = $("#fiscal-transaction-prev");
  const next = $("#fiscal-transaction-next");
  previous.disabled = next.disabled = true;
  notice(section, "Carregando transações…");
  try {
    const { entries, environment, more } = await api("/fiscal/transacoes?" + query);
    if (version !== routeVersion || request !== fiscalTransactionRequest) return;
    if (!entries.length && page > 1) {
      return loadFiscalTransactions(1, filters);
    }
    fiscalTransactionPage = page;
    fiscalTransactionQuery = filters;
    const environmentLabel = $("#fiscal-transactions-environment");
    environmentLabel.hidden = !environment;
    environmentLabel.textContent = environment === "1"
      ? "Situação fiscal em produção" : "Situação fiscal em homologação";
    const states = {
      nova: "Sem emissão", autorizada: "Autorizada", vinculada: "XML vinculado", pendente: "Aguardando retorno",
      rejeitada: "Rejeitada", ausente: "Envio não localizado", cancelada: "OS cancelada",
      venda_cancelada: "Venda cancelada",
      classificar: "Classificar itens da OS", informar_servico: "Informar o valor do serviço", configurar: "Configuração pendente",
    };
    const stateTitles = {
      nova: "Nenhuma nota fiscal emitida ou anexada para esta venda.",
      autorizada: "Nota fiscal emitida e autorizada na SEFAZ por este sistema.",
      vinculada: "Nota fiscal emitida fora do sistema e anexada manualmente a esta venda.",
      venda_cancelada: "Venda cancelada; não gera emissão fiscal.",
    };
    renderTable($("#fiscal-transaction-table"), ["Transação", "Data", "Valor", "Situação fiscal", "Ação"], entries.map(entry => {
      const sale = entry.model === "65";
      const reference = sale ? "Venda " + entry.id : "OS " + orderNumber(entry.id) + " · NFS-e";
      const description = sale ? entry.items : [entry.customer, entry.service || entry.equipment].filter(Boolean).join(" · ");
      const title = node("span", reference);
      if (description) title.append(node("small", description.length > 150 ? description.slice(0, 149) + "…" : description, "commission-note"));
      const state = node("span", undefined, "fiscal-state-cell");
      const category = { nova: "unissued", autorizada: "issued", vinculada: "issued",
        cancelada: "cancelled", venda_cancelada: "cancelled" }[entry.state] || "other";
      const badge = node("span", states[entry.state] || entry.state, "fiscal-state fiscal-state--" + category);
      if (stateTitles[entry.state]) badge.title = stateTitles[entry.state];
      state.append(badge);
      const other = entry.note_environments.filter(value => value !== environment);
      if (other.length) {
        const labels = other.map(value => value === "1" ? "Produção" : "Homologação");
        state.append(node("small", "XML em " + labels.join(" e "), "commission-note"));
      }
      const amount = node("span", entry.amount_cents > 0 || sale ? price(entry.amount_cents) : "—");
      if (!sale && entry.amount_cents > 0) amount.append(node("small", "Serviços brutos", "commission-note"));
      const action = sale ? button(entry.cancelled_at ? "Detalhes" : "Abrir notas", () => showSale(entry.id, true))
        : link("Abrir NFS-e", "#ordens/" + entry.id + "/fiscal");
      return [title, dateText(entry.occurred_at.slice(0, 10)), amount, state, action];
    }), "Nenhuma transação encontrada.");
    $("#fiscal-transaction-pages").hidden = page === 1 && !more;
    $("#fiscal-transaction-page").textContent = "Página " + page;
    previous.disabled = page === 1;
    next.disabled = !more;
    notice(section);
  } catch (error) {
    if (version === routeVersion && request === fiscalTransactionRequest) notice(section, error.message, true);
  }
}

function refreshFiscalTransactions() {
  if (!$("#fiscal").hidden) void loadFiscalTransactions();
}

function readCertificateFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(reader.result.split(",", 2)[1]));
    reader.addEventListener("error", () => reject(new Error("Não foi possível ler o arquivo. Selecione-o novamente.")));
    reader.readAsDataURL(file);
  });
}

function addFiscalSetupRow(group, values = {}) {
  const template = $("#fiscal-" + group.dataset.fiscalRows + "-template");
  const row = template.content.firstElementChild.cloneNode(true);
  row.querySelectorAll("[data-fiscal-field]").forEach(field => {
    field.value = values[field.dataset.fiscalField] ?? "";
  });
  $("[data-remove-fiscal-row]", row).addEventListener("click", () => {
    row.remove();
    $("[data-add-fiscal-row]", group).focus();
  });
  $("[data-fiscal-row-list]", group).append(row);
  return row;
}

function addTaxProfileRow(container, values = {}) {
  const template = $("#tax-profile-template");
  const row = template.content.firstElementChild.cloneNode(true);
  row.querySelectorAll("[data-profile-field]").forEach((field) => {
    field.value = values[field.dataset.profileField] ?? (field.dataset.profileField === "tipo" ? "mercadoria" : "");
  });
  $("[data-remove-tax-profile]", row).addEventListener("click", () => row.remove());
  container.append(row);
  return row;
}

function initFiscalSetup() {
  const dialog = $("#fiscal-setup-dialog");
  const form = $("#fiscal-setup-form");
  const loading = $("#fiscal-setup-loading");
  const groups = Array.from(form.querySelectorAll("[data-fiscal-rows]"));
  const fields = Array.from(form.querySelectorAll("[name]"));
  const profileList = $("[data-tax-profile-list]", form);
  let edit;
  let opening = 0;

  fiscalIssuerCep = attachCepLookup(form, {
    cep: "emitente.cep",
    street: "emitente.logradouro",
    number: "emitente.numero",
    district: "emitente.bairro",
    city: "emitente.municipio",
    uf: "emitente.uf",
    ibge: "emitente.ibge",
  });
  $("[data-add-tax-profile]", form).addEventListener("click", () => {
    const row = addTaxProfileRow(profileList);
    $("input", row).focus();
  });
  for (const group of groups) {
    $("[data-add-fiscal-row]", group).addEventListener("click", () => $("input", addFiscalSetupRow(group)).focus());
  }
  form.addEventListener("invalid", event => {
    const section = event.target.closest("details");
    if (section) section.open = true;
  }, true);
  $("#open-fiscal-setup").addEventListener("click", async () => {
    const request = ++opening;
    form.hidden = true;
    loading.textContent = "Carregando configuração…";
    loading.classList.remove("error");
    loading.hidden = false;
    dialog.showModal();
    try {
      const result = await api("/fiscal/configuracao");
      if (request !== opening || !dialog.open) return;
      edit = result;
      form.elements.namedItem("nfse.leiaute").replaceChildren(...edit.layouts.map(layout => new Option(layout, layout)));
      for (const field of fields) {
        const value = field.name.split(".").reduce((section, key) => section?.[key], edit.settings);
        if (field.type === "checkbox") field.checked = value === true;
        else field.value = value ?? "";
      }
      fiscalIssuerCep.reset(edit.settings.emitente?.cep || "");
      profileList.replaceChildren();
      for (const profile of edit.settings.perfis_tributarios || []) addTaxProfileRow(profileList, profile);
      for (const group of groups) {
        $("[data-fiscal-row-list]", group).replaceChildren();
        for (const row of edit.settings.nfce[group.dataset.fiscalRows] || []) addFiscalSetupRow(group, row);
      }
      form.querySelectorAll("details").forEach(section => { section.open = false; });
      notice(form);
      loading.hidden = true;
      form.hidden = false;
      form.elements.ambiente.focus();
    } catch (error) {
      if (request !== opening || !dialog.open) return;
      loading.classList.add("error");
      loading.textContent = error.message;
    }
  });

  handleSubmit(form, async () => {
    const settings = {};
    for (const field of fields) {
      const keys = field.name.split(".");
      const name = keys.pop();
      const section = keys.reduce((parent, key) => (parent[key] ??= {}), settings);
      section[name] = field.type === "checkbox" ? field.checked : field.value;
    }
    settings.emitente.cep = cepDigits(settings.emitente.cep);
    settings.perfis_tributarios = Array.from(profileList.children, (row) =>
      Object.fromEntries(Array.from(row.querySelectorAll("[data-profile-field]"), (field) => [field.dataset.profileField, field.value])));
    for (const group of groups) {
      settings.nfce[group.dataset.fiscalRows] = Array.from($("[data-fiscal-row-list]", group).children, row =>
        Object.fromEntries(Array.from(row.querySelectorAll("[data-fiscal-field]"), field => [field.dataset.fiscalField, field.value])));
    }
    const confirmProduction = settings.ambiente === "producao" && edit.settings.ambiente !== "producao";
    if (confirmProduction && !confirm("Alterar o ambiente para produção? As notas emitidas nesse ambiente têm validade fiscal.")) return;
    const request = opening;
    const fiscal = await api("/fiscal/configuracao", "PUT", { revision: edit.revision, settings, confirm_production: confirmProduction });
    config.tax_profiles = settings.perfis_tributarios
      .filter((p) => p.nome)
      .map((p) => ({
        id: (p.id || p.nome.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")),
        nome: p.nome, tipo: p.tipo || "mercadoria", icms_code: p.icms_code || "",
      }));
    if (settings.emitente.uf) config.issuer_uf = settings.emitente.uf.toUpperCase();
    populateTaxProfileSelect();
    ++fiscalRequest;
    if (request === opening && dialog.open) dialog.close();
    if (!$("#fiscal").hidden) {
      renderFiscalConfiguration(fiscal);
      refreshFiscalTransactions();
      void loadPendingFiscalProducts(routeVersion);
      const saved = $("#fiscal-setup-saved");
      saved.textContent = "Configuração fiscal salva.";
      saved.hidden = false;
    }
  });
}

function syncSalePaymentFields(form) {
  const { pix_type, integration, acquirer, brand, authorization } = form.elements;
  const pix = form.dataset.payment === "Pix";
  const card = ["Cartão de débito", "Cartão de crédito"].includes(form.dataset.payment);
  const electronic = card || (pix && pix_type.value === "dynamic");
  $("[data-pix]", form).hidden = !pix;
  pix_type.disabled = !pix;
  pix_type.required = pix;
  $("[data-electronic]", form).hidden = !electronic;
  for (const field of [integration, acquirer, authorization]) field.disabled = !electronic;
  integration.required = electronic;
  acquirer.required = electronic && integration.value === "1";
  authorization.required = electronic && (pix || integration.value === "1");
  $("[data-card-brand]", form).hidden = !card;
  brand.disabled = !card;
  $("[data-authorization-label]", form).textContent = pix ? "ID EndToEnd do Pix (E2E)" : "Código de autorização do cartão";
}

function openEmission(form, record, path) {
  form.reset();
  form.dataset.path = path;
  form.dataset.revision = record.revision || "";
  notice(form);
  if (form.id === "order-issue") {
    const doc = record.document || {};
    const gross = (doc.service_price_cents || 0) + (doc.items || []).filter(x => x.fiscal_kind === "service")
      .reduce((v, x) => v + Math.floor((x.quantity_milli * x.price_cents + 500) / 1000), 0);
    form.elements.competence.value = today();
    form.elements.service_amount.value = doc.discount_cents || doc.pix_price_cents != null ? "" : decimalText(gross, 2);
  } else {
    form.dataset.payment = record.payment;
    syncSalePaymentFields(form);
    $("[data-other]", form).hidden = record.payment !== "Outro";
  }
  displayEmission(form, record.emission);
}

async function transmitFiscal(form, action) {
  const path = form.dataset.path;
  if (form.dataset.busy === "yes") return;
  const input = values(form);
  input.environment = form.dataset.environment;
  if (action === "emitir") {
    if (form.id === "order-issue") {
      if (orderEditVersion !== savedOrderEditVersion) {
        notice(form, "Salve a OS antes de emitir.", true);
        return;
      }
      input.revision = Number(form.dataset.revision);
      input.amount_cents = decimalUnits(input.service_amount, 2, 999999999);
    }
    const label = form.id === "order-issue" ? "NFS-e da OS" : "NFC-e da venda";
    const value = form.id === "order-issue" ? " por " + price(input.amount_cents) : "";
    if (!confirm("Transmitir a " + label + " " + path.split("/")[2] + value + " em " +
        (input.environment === "1" ? "PRODUÇÃO, com validade fiscal" : "homologação") + "?")) return;
  }
  form.dataset.busy = "yes";
  const submit = $("button[type=submit]", form);
  submit.disabled = true;
  $("[data-consult]", form).disabled = true;
  notice(form, "Aguardando retorno da autoridade fiscal…");
  try {
    const result = await api(path + "/" + action, "POST", input);
    refreshFiscalTransactions();
    if (form.dataset.path !== path) return;
    displayEmission(form, { ...result, environment: input.environment });
    const documents = form.nextElementSibling;
    renderFiscalDocuments(documents, result.documents);
    if (form.id === "sale-issue") {
      const nfe55 = $("#sale-nfe55");
      if (["autorizada", "pendente", "ausente"].includes(result.state)) {
        displaySaleNfe55(nfe55, {environment: input.environment, state: "bloqueada",
          message: "Confira o envio da NFC-e antes de emitir uma NF-e."});
      } else if (result.state === "rejeitada" && nfe55.dataset.state === "bloqueada") {
        displaySaleNfe55(nfe55, {environment: input.environment, state: "nova"});
      }
    }
    notice(form);
  } catch (error) {
    if (form.dataset.path === path) {
      notice(form, error.message, true);
      submit.disabled = !["nova", "ausente", "rejeitada"].includes(form.dataset.state);
    }
  } finally {
    form.dataset.busy = "";
    $("[data-consult]", form).disabled = false;
  }
}

function notice(parent, message = "", error = false) {
  const target = $(".notice", parent);
  target.textContent = message;
  target.classList.toggle("error", error);
  target.hidden = !message;
}

function handleSubmit(form, task) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = $("button[type=submit]", form);
    if (submit.disabled) return;
    const data = values(form);
    notice(form);
    submit.disabled = true;
    try {
      await task(data);
    } catch (error) {
      notice(form, error.message, true);
    } finally {
      submit.disabled = false;
      if (form === saleForm) renderCart();
      if (form === orderStageForm || form === workForm) syncOrderButtons();
    }
  });
}

function addOptions(select, options) {
  for (const option of options) select.add(new Option(option, option));
}

function renderTable(target, headings, records, empty = "Nenhum registro encontrado.") {
  if (!records.length) {
    target.replaceChildren(node("p", empty, "empty"));
    return;
  }
  const table = node("table");
  const header = table.createTHead().insertRow();
  headings.forEach((title) => {
    const cell = node("th", title);
    cell.scope = "col";
    header.append(cell);
  });
  const body = table.createTBody();
  for (const record of records) {
    const row = body.insertRow();
    for (const value of record) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    }
  }
  target.replaceChildren(table);
}

const stageTones = new Map([
  ["Recebida", "received"], ["Em avaliação", "assessment"], ["Aguardando aprovação", "approval"],
  ["Em manutenção", "repair"], ["Pronta para retirada", "ready"], ["Entregue", "delivered"], ["Cancelada", "cancelled"],
]);
const queueStages = [
  ["Recebida", "Recebidas"], ["Em avaliação", "Em avaliação"], ["Aguardando aprovação", "Aguardando aprovação"],
  ["Em manutenção", "Em manutenção"], ["Pronta para retirada", "Prontas para retirada"],
];

function statusPill(stage) {
  const pill = node("span", stage, "status-pill");
  pill.dataset.tone = stageTones.get(stage) || "received";
  return pill;
}

function syncOrderFilters() {
  const stage = searchForm.elements.stage.value;
  $("#clear-order-search").hidden = !stage && !searchForm.elements.q.value.trim();
  $("#order-stage-overview").querySelectorAll("button").forEach((tile) => {
    tile.setAttribute("aria-pressed", String(tile.dataset.stage === stage));
  });
}

function initOrderOverview() {
  const overview = $("#order-stage-overview");
  for (const [stage, title] of queueStages) {
    const tile = button(title, () => {
      searchForm.elements.stage.value = searchForm.elements.stage.value === stage ? "" : stage;
      searchForm.requestSubmit();
    });
    tile.className = "stage-tile";
    tile.dataset.stage = stage;
    tile.dataset.tone = stageTones.get(stage);
    tile.replaceChildren(node("span", title, "stage-tile-label"), node("strong", "—", "stage-tile-count"));
    overview.append(tile);
  }
  syncOrderFilters();
}

let receptionQueueRequest = 0;
async function refreshReceptionQueue() {
  const version = ++receptionQueueRequest;
  const panel = $("#reception-stages");
  try {
    const result = await api("/order-stages");
    if (version !== receptionQueueRequest) return;
    const counts = new Map(result.map(({stage, count}) => [stage, count]));
    panel.replaceChildren(...queueStages.map(([stage, label]) => {
      const row = link("", "#ordens");
      row.className = "queue-shortcut";
      row.dataset.tone = stageTones.get(stage);
      row.append(node("span", label), node("strong", counts.get(stage) ?? 0));
      row.addEventListener("click", () => {
        searchForm.elements.q.value = "";
        searchForm.elements.stage.value = stage;
      });
      return row;
    }));
  } catch {
    if (version === receptionQueueRequest) panel.replaceChildren(node("p", "Fila indisponível no momento.", "empty"));
  }
}

async function renderOrders(version) {
  const query = new URLSearchParams(values(searchForm));
  const [orders, counts] = await Promise.all([api("/orders?" + query), api("/order-stages")]);
  if (version !== routeVersion) return;
  const countsByStage = new Map(counts.map(({ stage, count }) => [stage, count]));
  $("#order-stage-overview").querySelectorAll("button").forEach((tile) => {
    $(".stage-tile-count", tile).textContent = countsByStage.get(tile.dataset.stage) ?? 0;
  });
  syncOrderFilters();
  $("#order-result-count").textContent = orders.length === 1 ? "1 ordem encontrada" : orders.length + " ordens encontradas";
  renderTable($("#orders-table"), ["OS", "Cliente", "Equipamento", "Entrada", "Situação", "Ação"],
    orders.map((order) => [
      node("strong", orderNumber(order.id), "queue-number"), order.customer, order.equipment,
      dateText(order.received_on), statusPill(order.stage),
      link("Abrir", "#ordens/" + order.id),
    ]), "Nenhuma ordem encontrada.");
}

function syncOrderButtons() {
  $("button[type=submit]", workForm).disabled = savingOrder;
  $("button[type=submit]", orderStageForm).disabled = !activeOrder || savingOrder
    || orderStageForm.elements.stage.value === activeOrder.stage;
}

function renderOrderStatus(order) {
  $("#order-stage").replaceChildren(statusPill(order.stage));
  orderStageForm.elements.stage.value = order.stage;
  const history = $("#order-stage-history");
  history.replaceChildren();
  for (const event of order.stage_history) {
    const item = node("li");
    const date = event.changed_at
      ? time.format(new Date(event.changed_at)) : "Situação anterior à implantação do histórico";
    item.append(statusPill(event.stage), node("span", date, "stage-event-date"));
    history.append(item);
  }
  syncOrderButtons();
}

function renderOrder(order, fromFiscal = false) {
  activeOrder = order;
  $("#order-title").textContent = "OS " + orderNumber(order.id);
  $("#order-detail-subtitle").textContent = order.equipment + " · " + order.customer;
  renderOrderStatus(order);
  notice(orderStageForm);
  draftFeedback();
  $("#order-document").href = "/os/" + order.id;
  renderQuoteAction(order);
  orderEditVersion = savedOrderEditVersion = 0;
  const facts = [
    ["Cliente", order.customer], ["Telefone", order.phone || "—"],
    ["Equipamento / veículo", order.equipment], ["Data de entrada", dateText(order.received_on)],
    ["Observações de entrada", order.condition_notes || "—"],
  ];
  const summary = $("#order-facts");
  summary.replaceChildren();
  for (const [label, value] of facts) {
    const field = node("div", undefined, label === "Observações de entrada" ? "wide" : "");
    const detail = node("dd", value);
    if (label === "Telefone") detail.id = "order-phone-fact";
    field.append(node("dt", label), detail);
    summary.append(field);
  }
  workForm.elements.work_needed.value = order.work_needed;
  workForm.elements.phone.value = order.phone;
  const documentData = order.document || {};
  for (const name of ["customer_doc", "address", "brand", "model", "plate", "diagnosis", "payment_terms", "warranty", "notes"]) {
    workForm.elements[name].value = documentData[name] || "";
  }
  workForm.elements.kind.value = documentData.kind || "equipment";
  workForm.elements.discount.value = documentData.discount_cents ? decimalText(documentData.discount_cents, 2) : "";
  $("#order-general-discount").hidden = !documentData.discount_cents;
  $("#order-subtotal-row").hidden = !documentData.discount_cents;
  workForm.elements.service_price.value = documentData.service_price_cents == null
    ? "" : decimalText(documentData.service_price_cents, 2);
  workForm.elements.quote_days.value = documentData.quote_days || "";
  workForm.elements.card_installments.value = documentData.card_installments || "";
  workForm.elements.pix_price.value = documentData.pix_price_cents == null ? "" : decimalText(documentData.pix_price_cents, 2);
  fillFiscalCodes(workForm, documentData.fiscal_codes);
  openEmission($("#order-issue"), order, "/orders/" + order.id + "/fiscal");
  openFiscalDocuments($("#order-fiscal-form"), "/orders/" + order.id + "/fiscal", order.fiscal_documents);
  $("#order-items").replaceChildren();
  for (const item of documentData.items || []) addOrderItem(item);
  updateMaintenanceFields();
  refreshOrderTotal();
  notice(workForm);
  $("#orders-list").hidden = true;
  $("#order-detail").hidden = false;
  const back = $("#order-detail-back");
  back.href = fromFiscal ? "#fiscal" : "#ordens";
  back.textContent = fromFiscal ? "Voltar ao histórico fiscal" : "Voltar às ordens";
  if (fromFiscal) {
    const notes = $("#order-notes-panel");
    notes.open = true;
    $("summary", notes).focus();
  }
}

function renderQuoteAction(order) {
  const action = $("#order-whatsapp");
  action.hidden = order.quote_whatsapp !== "available";
  action.href = "/os/" + order.id + "/whatsapp";
  $("#order-whatsapp-hint").hidden = order.quote_whatsapp !== "no_phone";
}

function draftFeedback(message = "", error = false) {
  const feedback = $("#order-draft-feedback");
  feedback.textContent = message;
  feedback.hidden = !message;
  feedback.classList.toggle("error", error);
}

function draftInputs() {
  const { brand, model, work_needed, diagnosis } = workForm.elements;
  return { brand: brand.value.trim(), model: model.value.trim(), brief: work_needed.value.trim(), findings: diagnosis.value.trim() };
}

async function requestOrderDraft() {
  const button = $("#generate-order-draft");
  const id = activeOrder.id;
  const version = routeVersion;
  const inputs = draftInputs();
  if (!inputs.brief) {
    draftFeedback("Escreva uma descrição breve do serviço.", true);
    workForm.elements.work_needed.focus();
    return;
  }
  button.disabled = true;
  draftFeedback("Preparando o texto para revisão…");
  try {
    const {preview} = await api("/orders/" + id + "/draft", "POST", inputs);
    if (version !== routeVersion) return;
    if (JSON.stringify(inputs) !== JSON.stringify(draftInputs())) {
      draftFeedback("Os dados mudaram. Abra a revisão novamente.", true);
      return;
    }
    orderDraftReview = {inputs, id, version};
    fillDraftReview(preview);
    notice(draftReviewForm);
    draftFeedback();
    draftReviewDialog.showModal();
  } catch (error) {
    if (version === routeVersion) draftFeedback(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function fillDraftReview(preview) {
  for (const [name, value] of Object.entries(preview)) draftReviewForm.elements[name].value = value;
}

async function sendOrderDraft(data) {
  const review = orderDraftReview;
  const {inputs, id, version} = review;
  const current = () => review === orderDraftReview && version === routeVersion && activeOrder?.id === id
    && JSON.stringify(inputs) === JSON.stringify(draftInputs());
  if (!current()) throw new Error("Os dados da OS mudaram. Abra a revisão novamente.");
  notice(draftReviewForm, "Gerando rascunho com o Gemini…");
  const fields = draftReviewForm.querySelectorAll("input, textarea");
  fields.forEach(field => { field.readOnly = true; });
  let draft;
  try {
    draft = await api("/orders/" + id + "/draft", "POST", {...data, send: true});
  } finally {
    fields.forEach(field => { field.readOnly = false; });
  }
  if (!draftReviewDialog.open || review !== orderDraftReview) return;
  if (!current()) throw new Error("Os dados da OS mudaram. Abra a revisão novamente.");
  if (draft.preview) {
    fillDraftReview(draft.preview);
    notice(draftReviewForm, "Mais dados foram mascarados. Confira o texto antes de enviar.");
    return;
  }
  orderDraft = {draft, inputs, id};
  $("#draft-diagnosis").textContent = draft.diagnosis;
  $("#draft-service").textContent = draft.work_needed;
  draftReviewDialog.close();
  orderDraftDialog.showModal();
}

function applyOrderDraft() {
  orderDraftDialog.close();
  if (!orderDraft || activeOrder?.id !== orderDraft.id
      || JSON.stringify(orderDraft.inputs) !== JSON.stringify(draftInputs())) {
    draftFeedback("Os dados mudaram. Gere o rascunho novamente.", true);
    return;
  }
  workForm.elements.diagnosis.value = orderDraft.draft.diagnosis;
  workForm.elements.work_needed.value = orderDraft.draft.work_needed;
  orderEditVersion++;
  draftFeedback("Rascunho inserido. Revise e salve a OS.");
  workForm.elements.work_needed.focus();
}

function decimalText(value, places) {
  return (value / 10 ** places).toFixed(places).replace(".", ",");
}

function decimalUnits(value, places, maximum, wholeDigits = 7) {
  const parts = value.trim().split(/[,.]/);
  if (parts.length > 2 || !/^\d+$/.test(parts[0]) || parts[0].length > wholeDigits) return null;
  const decimal = parts[1] || "";
  if (!/^\d*$/.test(decimal) || decimal.length > places || (parts.length === 2 && !decimal)) return null;
  const units = Number(parts[0]) * 10 ** places + Number(decimal.padEnd(places, "0"));
  return units <= maximum ? units : null;
}

function addOrderItem(item) {
  appendQuoteLine($("#order-items"), item, () => {
    orderEditVersion++;
    refreshOrderTotal();
  }, $("#add-order-item"));
}

function appendQuoteLine(container, item, onRemove, fallbackFocus) {
  const row = node("div", undefined, "order-item");
  const name = node("textarea");
  name.maxLength = 350;
  name.rows = 2;
  name.value = item?.name || "";
  name.required = true;
  name.readOnly = Boolean(item?.product_id);
  const quantity = node("input");
  quantity.inputMode = item?.product_id ? "numeric" : "decimal";
  quantity.maxLength = 8;
  quantity.required = true;
  quantity.value = item ? decimalText(item.quantity_milli, 3).replace(/0+$/, "").replace(/,$/, "") : "1";
  if (item?.product_id) {
    row.dataset.productId = item.product_id;
    quantity.pattern = "[0-9]{1,4}";
    quantity.title = "Informe de 1 a 9999 unidades";
  }
  const unit = node("input");
  unit.inputMode = "decimal";
  unit.maxLength = 11;
  unit.required = true;
  unit.value = item ? decimalText(item.price_cents, 2) : "0,00";
  for (const [title, input] of [["Descrição", name], ["Qtd.", quantity], ["Unitário (R$)", unit]]) {
    const label = node("label", title);
    label.append(input);
    row.append(label);
  }
  const subtotal = node("div", undefined, "order-item-amount");
  subtotal.append(node("span", "Subtotal"), node("strong", "—", "order-item-subtotal"));
  row.append(subtotal);
  row.append(button("Remover", () => {
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    onRemove();
    (next ? $("input", next) : fallbackFocus).focus();
  }));
  if (container.id === "order-items") {
    const type = node("select");
    type.className = "order-item-kind";
    type.add(new Option("A classificar", ""));
    type.add(new Option("Peça ou produto", "part"));
    type.add(new Option("Serviço", "service"));
    type.value = item?.product_id ? "part" : item?.fiscal_kind || "";
    type.disabled = Boolean(item?.product_id);
    const label = node("label", "Tipo do item", "order-item-kind-field");
    label.append(type);
    row.append(label);
  }
  container.append(row);
  if (!item) name.focus();
}

function quoteLines(container) {
  return [...container.children].map((row) => {
    const [quantity, unit] = row.querySelectorAll("input");
    const quantity_milli = decimalUnits(quantity.value, 3, 9999999);
    const price_cents = decimalUnits(unit.value, 2, 999999999);
    const item = { name: $("textarea", row).value.trim(), quantity_milli, price_cents };
    if (row.dataset.productId) item.product_id = Number(row.dataset.productId);
    const type = $(".order-item-kind", row);
    if (type?.value) item.fiscal_kind = type.value;
    return item;
  });
}

function quoteLineTotals(container, items) {
  const amounts = items.map((item) => {
    if (!(item.quantity_milli > 0) || item.price_cents === null) return null;
    const whole = Math.floor(item.quantity_milli / 1000) * item.price_cents;
    const fraction = Math.floor(((item.quantity_milli % 1000) * item.price_cents + 500) / 1000);
    return whole + fraction;
  });
  container.querySelectorAll(".order-item-subtotal").forEach((output, index) => {
    output.textContent = amounts[index] === null ? "—" : price(amounts[index]);
  });
  return amounts;
}

function refreshOrderTotal() {
  const container = $("#order-items");
  const items = quoteLines(container);
  const amounts = quoteLineTotals(container, items);
  const discount = decimalUnits(workForm.elements.discount.value.trim() || "0", 2, 999999999);
  const servicePrice = decimalUnits(workForm.elements.service_price.value.trim() || "0", 2, 999999999);
  const subtotal = servicePrice !== null && amounts.every((amount) => amount !== null)
    ? amounts.reduce((sum, amount) => sum + amount, servicePrice) : null;
  const total = subtotal !== null && discount !== null && discount <= subtotal ? subtotal - discount : null;
  $("#order-items-empty").hidden = Boolean(items.length);
  $("#add-order-item").disabled = items.length >= 60;
  $("#add-order-product").disabled = items.length >= 60;
  $("#order-subtotal").textContent = subtotal === null ? "—" : price(subtotal);
  $("#order-total").textContent = total === null ? "—" : price(total);
  const fiscalAmounts = $("#order-fiscal-amounts");
  const byType = { service: servicePrice || 0, part: 0, unclassified: 0 };
  items.forEach((item, index) => { byType[item.fiscal_kind || "unclassified"] += amounts[index] || 0; });
  const fiscalTotals = ["Serviços " + price(byType.service), "Peças e produtos " + price(byType.part)];
  if (items.some((item) => !item.fiscal_kind)) fiscalTotals.push("A classificar " + price(byType.unclassified));
  fiscalAmounts.textContent = subtotal === null ? "Confira os valores dos itens." : "Valores brutos · " + fiscalTotals.join(" · ");
  renderPaymentPreview(workForm, "order", total);
}

function renderPaymentPreview(form, prefix, total) {
  const installments = Number(form.elements.card_installments.value);
  let card = "";
  if (installments && total > 0) {
    const amount = Math.floor(total / installments);
    const remainder = total % installments;
    card = (installments - remainder) + "x de " + price(amount);
    if (remainder) card += " + " + remainder + "x de " + price(amount + 1);
  }
  $("#" + prefix + "-card-preview").textContent = card;
  const input = form.elements.pix_price.value.trim();
  const pix = input ? decimalUnits(input, 2, 999999999) : null;
  const invalid = Boolean(input) && (pix === null || (total !== null && pix > total));
  const preview = $("#" + prefix + "-pix-preview");
  preview.classList.toggle("error", invalid);
  if (invalid) {
    preview.textContent = pix === null ? "Informe um valor válido." : "O Pix deve ser menor ou igual ao valor cheio.";
  } else {
    preview.textContent = pix !== null && total > pix ? "Economia de " + price(total - pix) : "";
  }
}

function updateMaintenanceFields() {
  const vehicle = workForm.elements.kind.value === "vehicle";
  $("#order-brand").hidden = vehicle;
  $("#order-plate").hidden = !vehicle;
}

function stockDisplay(product) {
  if (product.stock === 0) return node("span", "Sem estoque", "stock-empty");
  const result = node("span", String(product.stock));
  if (product.stock_minimum != null && product.stock <= product.stock_minimum) {
    result.append(node("span", "Estoque baixo", "stock-low"));
  }
  return result;
}

function renderCatalog() {
  const normalize = (value) => value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const query = normalize($("#catalog-search").value.trim());
  const stock = $("#catalog-stock").value;
  const filtered = products.filter((p) =>
    normalize([p.name, p.sku, "#" + p.id].join(" ")).includes(query) &&
    (!stock || (stock === "available" ? p.stock > 0 : p.stock === 0)));
  $("#catalog-count").textContent = filtered.length === 1 ? "1 produto" : filtered.length + " produtos";
  renderTable($("#products-table"), ["Código", "Produto", "Preço", "Custo", "Estoque", "Ação"],
    filtered.map((product) => [
      product.sku || "#" + product.id, product.name, price(product.price_cents),
      product.cost_cents === null ? "—" : price(product.cost_cents), stockDisplay(product),
      button("Editar", () => editProduct(product)),
    ]), products.length ? "Nenhum produto corresponde aos filtros." : "Cadastre o primeiro produto da loja.");
}

async function loadProducts(version = routeVersion) {
  const result = await api("/products");
  if (version !== routeVersion) return;
  products = result;
  renderCatalog();
  const select = itemForm.elements.product_id;
  const selected = select.value;
  select.replaceChildren(new Option("Selecione", ""));
  for (const product of products) {
    if (product.stock) select.add(new Option(product.name + " · " + (product.sku || "#" + product.id), product.id));
  }
  if ([...select.options].some((option) => option.value === selected)) select.value = selected;
  for (const id of cart.keys()) {
    const fresh = products.find((product) => product.id === id);
    if (fresh) cart.get(id).product = fresh;
    else cart.delete(id);
  }
  renderCart();
}

function editProduct(product) {
  activeProduct = product;
  productForm.reset();
  populateTaxProfileSelect();
  fillFiscalCodes(productForm, product?.fiscal_codes);
  $("#product-title").textContent = product ? "Editar produto" : "Novo produto";
  $("#cancel-product").hidden = !product;
  for (const field of ["tax_profile", "origem", "gtin", "unidade_comercial", "cest"]) {
    if (productForm.elements[field]) productForm.elements[field].value = product?.[field] ?? "";
  }
  if (product) {
    for (const key of ["sku", "name", "stock", "condition", "description"]) {
      productForm.elements[key].value = product[key];
    }
    productForm.elements.stock_minimum.value = product.stock_minimum ?? "";
    productForm.elements.price.value = (product.price_cents / 100).toFixed(2).replace(".", ",");
    productForm.elements.cost.value = product.cost_cents === null ? "" :
      (product.cost_cents / 100).toFixed(2).replace(".", ",");
    const panel = $("details.fiscal-panel", productForm);
    if (panel && location.hash.startsWith("#produtos/")) panel.open = true;
    productForm.elements.name.focus();
  }
  notice(productForm);
}

function negotiatedPrice(item) {
  return item.negotiated.trim()
    ? decimalUnits(item.negotiated, 2, item.product.price_cents)
    : item.product.price_cents;
}

function saleAmounts() {
  const lines = [...cart.values()].map((item) => ({ ...item, unitPrice: negotiatedPrice(item) }));
  const subtotal = lines.reduce((sum, item) => sum + item.unitPrice * item.quantity, 0);
  const input = saleForm.elements.discount.value.trim();
  const discount = input ? decimalUnits(input, 2, subtotal, 13) : 0;
  const invalid = lines.some(({ product, quantity, unitPrice }) => unitPrice === null || product.stock < quantity);
  return { lines, subtotal, discount, valid: lines.length > 0 && !invalid && discount !== null };
}

function renderSaleTotals() {
  const { lines, subtotal, discount, valid } = saleAmounts();
  const saving = saleForm.dataset.saving === "yes";
  const input = saleForm.elements.discount;
  input.disabled = saving;
  input.setAttribute("aria-invalid", String(discount === null));
  $("#sale-discount-error").hidden = discount !== null;
  $("#sale-total").textContent = valid ? price(subtotal - discount) : lines.length ? "—" : price(0);
  $("button[type=submit]", saleForm).disabled = !valid || saving;
  $("#sale-commission").hidden = !saleForm.elements.seller_id.value;
  let cumulative = 0n;
  let allocated = 0n;
  let commission = 0;
  if (valid && subtotal) {
    for (const { unitPrice, quantity, rate } of lines) {
      const gross = unitPrice * quantity;
      cumulative += BigInt(gross);
      // Mesmo rateio em centavos usado ao gravar a venda.
      const nextAllocated = BigInt(discount) * cumulative / BigInt(subtotal);
      const net = gross - Number(nextAllocated - allocated);
      allocated = nextAllocated;
      commission += Math.floor((net * rate + 50) / 100);
    }
  }
  $("#sale-commission-total").textContent = valid ? price(commission) : "—";
}

function renderCart() {
  const entries = [...cart.values()];
  const withSeller = Boolean(saleForm.elements.seller_id.value);
  renderSaleTotals();
  const headings = ["Produto", "Qtd.", "Preço unitário", "Subtotal"];
  if (withSeller) headings.push("Comissão");
  headings.push("Ação");
  renderTable($("#cart-table"), headings, entries.map((item) => {
    const { product, quantity } = item;
    const unit = node("input");
    unit.inputMode = "decimal";
    unit.maxLength = 10;
    unit.value = item.negotiated;
    unit.placeholder = decimalText(product.price_cents, 2);
    unit.setAttribute("aria-label", "Preço negociado para " + product.name + " em reais");
    unit.disabled = saleForm.dataset.saving === "yes";
    const amount = node("span");
    const error = node("small", "Informe um valor de até " + price(product.price_cents) + ".", "field-error");
    error.id = "sale-unit-error-" + product.id;
    unit.setAttribute("aria-describedby", error.id);
    const updatePrice = () => {
      const unitPrice = negotiatedPrice(item);
      unit.setAttribute("aria-invalid", String(unitPrice === null));
      error.hidden = unitPrice !== null;
      amount.textContent = unitPrice === null ? "—" : price(unitPrice * quantity);
    };
    unit.addEventListener("input", () => {
      item.negotiated = unit.value;
      updatePrice();
      renderSaleTotals();
    });
    updatePrice();
    const unitCell = node("div", undefined, "sale-unit-price");
    unitCell.append(unit, error);
    const row = [product.name, quantity > product.stock ? quantity + " (estoque: " + product.stock + ")" : quantity,
      unitCell, amount];
    if (withSeller) {
      const rate = node("select");
      rate.setAttribute("aria-label", "Comissão de " + product.name);
      for (const option of config.commission_rates) rate.add(new Option(option.rate + "%", option.rate));
      rate.value = item.rate;
      rate.disabled = saleForm.dataset.saving === "yes";
      rate.addEventListener("change", () => {
        item.rate = Number(rate.value);
        renderSaleTotals();
      });
      row.push(rate);
    }
    row.push(button("Remover", () => {
        if (saleForm.dataset.saving === "yes") return;
        cart.delete(product.id);
        renderCart();
    }));
    return row;
  }), "Adicione produtos à venda.");
}

let saleDetailRequest = 0;
const saleCancelForm = $("#sale-cancel-form");

async function showSale(id, showNotes = false) {
  const version = routeVersion;
  const request = ++saleDetailRequest;
  try {
    const sale = await api("/sales/" + id);
    if (version !== routeVersion || request !== saleDetailRequest) return;
    $("#sale-title").textContent = "Venda " + sale.id;
    const info = [sale.cancelled_at && "Cancelada", time.format(new Date(sale.sold_at)), sale.payment, price(sale.total_cents)].filter(Boolean);
    if (sale.discount_cents) info.push("Desconto na venda " + price(sale.discount_cents));
    if (sale.seller && can("comissoes")) info.push(sale.seller, "Comissão " + price(sale.commission_cents));
    $("#sale-info").textContent = info.join(" · ");
    const fiscalSource = $("#sale-fiscal-source");
    fiscalSource.hidden = !sale.emission || Boolean(sale.cancelled_at);
    fiscalSource.textContent = sale.uses_current_fiscal_codes
      ? "Os códigos abaixo vêm do cadastro atual dos produtos e serão consultados novamente ao emitir."
      : "Os códigos abaixo foram registrados na venda. Consulte o XML para ver os dados da nota.";
    const headings = ["Produto", "Qtd.", "Valor unitário", "Total do item"];
    if (sale.seller && can("comissoes")) headings.push("Comissão");
    renderTable($("#sale-lines"), headings, sale.lines.map((item) => {
      const unit = node("span", price(item.price_cents));
      if (item.catalog_price_cents > item.price_cents) {
        unit.append(node("small", "Catálogo " + price(item.catalog_price_cents), "commission-note"));
      }
      const product = node("span", item.name + " · " + item.sku);
      const codes = item.fiscal_codes ?? {};
      const labels = { ncm: "NCM", cfop: "CFOP", icms_code: "CST/CSOSN", sn_activity: "cAtivSN",
        ibs_cbs_cst: "CST IBS/CBS", ibs_cbs_class: "cClassTrib" };
      const details = Object.entries(labels).filter(([key]) => codes[key]).map(([key, label]) => label + " " + codes[key]);
      if (details.length) product.append(node("small", details.join(" · "), "commission-note"));
      const row = [product, item.quantity, unit,
        price(item.price_cents * item.quantity - item.discount_cents)];
      if (sale.seller && can("comissoes")) row.push(item.voided_at ? "Estornada" : item.rate + "% · " + price(item.commission_cents));
      return row;
    }));
    openEmission($("#sale-issue"), sale, "/sales/" + id + "/fiscal");
    const nfe55 = $("#sale-nfe55");
    nfe55.reset();
    nfe55.dataset.path = "/sales/" + id + "/fiscal";
    nfe55.dataset.total = price(sale.total_cents);
    nfe55.dataset.payment = sale.payment;
    const customerName = (sale.customer_name || sale.cliente_nome || "").trim();
    if (
      customerName && customerName.toLocaleLowerCase("pt-BR") !== "não identificado"
      && !nfe55.elements.dest_name.value.trim()
    ) nfe55.elements.dest_name.value = customerName;
    delete nfe55.elements.operation.dataset.manual;
    delete nfe55.elements.final_consumer.dataset.manual;
    nfe55.elements.dest_ind_ie.value = "9";
    nfe55.elements.freight.value = "9";
    nfe55.elements.presence.value = "1";
    nfe55.elements.nature.value = "Venda de mercadoria";
    nfe55Cep?.reset("");
    syncNfe55DestIe(nfe55);
    $("[data-nfe55-upload]", nfe55).open = false;
    syncSalePaymentFields(nfe55);
    $("[data-other]", nfe55).hidden = sale.payment !== "Outro";
    displaySaleNfe55(nfe55, sale.nfe55);
    notice(nfe55);
    api("/customers").then((list) => {
      if (request !== saleDetailRequest) return;
      customers = list;
      const picker = $("#nfe55-customer-picker");
      if (picker) {
        picker.replaceChildren(new Option("Preencher manualmente", ""), ...list.map((c) =>
          new Option(c.name + (c.city ? " · " + c.city + "/" + c.uf : ""), c.id)));
      }
    }).catch(() => {});
    openFiscalDocuments($("#sale-fiscal-form"), "/sales/" + id + "/fiscal", sale.fiscal_documents);
    if (sale.cancelled_at) $(".actions", $("#sale-fiscal-form")).hidden = true;
    $("#sale-fiscal-form").closest("details").open = showNotes;
    const cancellation = $("#sale-cancellation");
    cancellation.hidden = !can("faturamento") || Boolean(sale.cancelled_at);
    cancellation.open = false;
    saleCancelForm.reset();
    saleCancelForm.dataset.saleId = sale.id;
    saleCancelForm.dataset.showNotes = showNotes ? "yes" : "";
    notice(saleCancelForm);
    const cancelled = $("#sale-cancelled");
    cancelled.hidden = !sale.cancelled_at;
    if (sale.cancelled_at) {
      cancelled.textContent = ["Cancelada em " + time.format(new Date(sale.cancelled_at)),
        sale.cancelled_by, sale.cancel_reason].join(" · ");
    }
    if (!$("#sale-dialog").open) $("#sale-dialog").showModal();
  } catch (error) {
    if (version === routeVersion && request === saleDetailRequest) {
      notice(showNotes ? $("#fiscal-transactions") : saleForm, error.message, true);
    }
  }
}

async function loadSales(version = routeVersion) {
  const sales = await api("/sales");
  if (version !== routeVersion) return;
  renderTable($("#sales-table"), ["Venda", "Cliente", "Itens", "Data", "Vendedor", "Total", "Situação", "Ação"],
    sales.map((sale) => {
      const items = Array.isArray(sale.items) ? sale.items : [];
      const labels = items.map((item) => item.quantity + "x " + item.name);
      const extra = labels.length - 1;
      const summary = labels.length
        ? labels[0] + (extra ? " + " + extra + (extra === 1 ? " item" : " itens") : "")
        : "—";
      const itemSummary = node("span", summary);
      if (labels.length) itemSummary.title = labels.join(" · ");
      const customerName = sale.customer_name || sale.cliente_nome || "";
      const unidentified = !customerName || customerName === "Não identificado";
      const customer = node("span", customerName || "Não identificado", unidentified ? "commission-note" : "");
      if (customerName) customer.title = customerName;
      return [
        sale.id, customer, itemSummary, time.format(new Date(sale.sold_at)), sale.seller || "—",
        price(sale.total_cents), sale.cancelled_at ? "Cancelada" : "Registrada",
        button("Detalhes", () => showSale(sale.id)),
      ];
    }), "Nenhuma venda registrada.");
}

async function loadSellers(version = routeVersion) {
  if (!can("comissoes")) return [];
  const sellers = await api("/sellers");
  if (version !== routeVersion) return [];
  const select = saleForm.elements.seller_id;
  const current = select.value;
  select.replaceChildren(new Option("Sem vendedor", ""));
  for (const seller of sellers) select.add(new Option(seller.name, seller.id));
  if (sellers.some((seller) => String(seller.id) === current)) select.value = current;
  renderCart();
  return sellers;
}

function openCommissionVoid(entry) {
  activeCommissionEntry = entry;
  commissionVoidForm.reset();
  notice(commissionVoidForm);
  $("#commission-void-summary").textContent =
    entry.description + " · " + price(entry.amount_cents) + ". O extrato vai conservar o motivo do estorno.";
  commissionVoidDialog.showModal();
}

function renderSellerStatement(seller) {
  activeSeller = seller;
  const balance = seller.entries.reduce((sum, entry) => sum + (entry.voided_at ? 0 : entry.amount_cents), 0);
  $("#commission-title").textContent = "Extrato de " + seller.name;
  $("#seller-balance").textContent = balance < 0
    ? "Adiantamento · " + price(-balance)
    : "Saldo a pagar · " + price(balance);
  const settle = $("#settle-commission");
  settle.hidden = !seller.entries.length || balance < 0;
  settle.textContent = balance > 0 ? "Quitar e fechar" : "Fechar período";
  settle.onclick = () => {
    closingCommission = { seller_id: seller.id, amount_cents: balance, request_key: requestKey() };
    $("#commission-settle-message").textContent = balance > 0
      ? "Confirme que " + seller.name + " recebeu " + price(balance) + ". O período será fechado."
      : "O saldo de " + seller.name + " já está quitado. O fechamento inicia um novo período com os totais zerados.";
    notice(commissionSettleForm);
    commissionSettleDialog.showModal();
  };
  const pdfRoot = "/comissoes/" + seller.id;
  $("#commission-pdf").href = pdfRoot + "/pdf";
  $("#commission-history").hidden = !seller.closed_periods.length;
  const periodList = $("#commission-periods");
  periodList.replaceChildren();
  for (const period of seller.closed_periods) {
    const item = node("li");
    const pdf = node("a", "Exportar PDF · Quitado em " + time.format(new Date(period.closed_at)));
    pdf.href = pdfRoot + "/" + period.id + "/pdf";
    pdf.target = "_blank";
    pdf.rel = "noopener";
    item.append(pdf);
    if (period === seller.closed_periods[0] && period.payment_id) {
      item.append(" ", button("Estornar quitação", () => openCommissionVoid({
        id: period.payment_id, description: "Quitação de comissão", amount_cents: -period.paid_cents,
      })));
    }
    periodList.append(item);
  }
  renderTable($("#commission-table"), ["Data", "Lançamento", "Venda", "Valor", "Ação"],
    seller.entries.map((entry) => {
      const description = node("span", entry.description);
      const details = entry.rate ? entry.rate + "%" + (entry.sale_id ? " · Venda " + entry.sale_id : " · Histórico antigo")
        : entry.is_reimbursement ? "Recebimento avulso" : "Pagamento";
      description.append(node("span", details, "commission-note"));
      const action = entry.voided_at ? node("span", "Estornado · " + entry.void_reason)
        : button("Estornar", () => openCommissionVoid(entry));
      return [
        time.format(new Date(entry.recorded_at)), description, entry.rate ? price(entry.sale_cents) : "—",
        price(entry.amount_cents), action,
      ];
    }), "Ainda não há lançamentos para este vendedor.");
  $("#commission-detail").hidden = false;
}

async function loadCommissions(id, version = routeVersion) {
  const sellers = await loadSellers(version);
  if (version !== routeVersion) return;
  const totals = { sold: 0, earned: 0, reimbursable: 0, paid: 0, balance: 0 };
  for (const key of Object.keys(totals)) {
    totals[key] = sellers.reduce((sum, seller) => sum + seller[key + "_cents"], 0);
    $("#commission-" + key).textContent = price(totals[key]);
  }
  renderTable($("#sellers-table"), ["Vendedor", "Total vendido", "Comissão", "Recebimentos", "Pago", "Saldo", "Ação"],
    sellers.map((seller) => [
      seller.name, price(seller.sold_cents), price(seller.earned_cents), price(seller.reimbursable_cents), price(seller.paid_cents),
      price(seller.balance_cents), link("Extrato", "#comissoes/" + seller.id),
    ]), "Cadastre um vendedor ou importe o histórico antigo.");
  if (!id) return;
  const summary = sellers.find((seller) => String(seller.id) === String(id));
  if (!summary) throw new Error("Vendedor não encontrado.");
  const statement = await api("/sellers/" + summary.id);
  if (version === routeVersion) renderSellerStatement(statement);
}

function labelDimensions() {
  const { width, height, number } = values(labelForm);
  return { width: Number(width), height: Number(height), number };
}

function renderLabel() {
  const target = $("#label-preview");
  const submit = $("button[type=submit]", labelForm);
  const browserPrint = $("#print-browser");
  if (!labelOrder || !labelForm.checkValidity()) {
    target.replaceChildren();
    submit.disabled = true;
    browserPrint.disabled = true;
    notice(labelForm);
    return false;
  }
  const { width, height, number } = labelDimensions();
  const sheet = node("div", undefined, "label-sheet");
  sheet.style.width = width + "mm";
  sheet.style.height = height + "mm";
  sheet.style.paddingInline = (2 + Math.max(0, width - 48) / 2) + "mm";
  const letterhead = node("div", undefined, "label-letterhead");
  if (width < 28) letterhead.classList.add("label-letterhead-compact");
  letterhead.append(node("strong", config.store.name), node("span", config.store.suffix));
  sheet.append(letterhead);
  const usePhone = number === "phone";
  const facts = [
    ["Nome", labelOrder.customer],
    [usePhone ? "Telefone" : "OS", usePhone ? labelOrder.phone : orderNumber(labelOrder.id)],
    ["Data", dateText(labelOrder.received_on)],
    ["Obs.", labelOrder.condition_notes || "—"],
  ];
  for (const [label, value] of facts) {
    const line = node("p");
    line.append(node("strong", label + " "), value);
    sheet.append(line);
  }
  target.replaceChildren(sheet);
  const lastLine = sheet.lastElementChild.getBoundingClientRect();
  const sheetBottom = sheet.getBoundingClientRect().bottom;
  const paddingBottom = parseFloat(getComputedStyle(sheet).paddingBottom);
  const fits = lastLine.bottom + paddingBottom <= sheetBottom + .01;
  const error = usePhone && !labelOrder.phone ? "Esta entrada não tem telefone cadastrado."
    : fits ? "" : "O conteúdo excede a etiqueta. Selecione uma medida maior para imprimir todas as observações.";
  const usbError = width > 58 ? "A impressora USB aceita papel de até 58 mm." : "";
  notice(labelForm, error || usbError, true);
  submit.disabled = Boolean(error || usbError || sendingLabel);
  browserPrint.disabled = Boolean(error || sendingLabel);
  return !error;
}

function saveLabelPreferences(dimensions) {
  try {
    localStorage.setItem("preferencias-etiqueta", JSON.stringify(dimensions));
  } catch {
    // A impressão continua disponível mesmo com armazenamento local bloqueado.
  }
}

function openLabel(order) {
  if (!order) return;
  labelOrder = order;
  labelDialog.showModal();
  renderLabel();
}

const customerForm = $("#customer-form");
const receptionCustomer = $("#reception-customer");
const customerOptions = $("#reception-customer-options");
let customers = [];
let editedCustomer;
let requestedCustomer;
let customerKey = requestKey();
let highlightedCustomer = -1;

function normalizeCustomerSearch(value) {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

function showCustomers() {
  const query = normalizeCustomerSearch($("#customer-search").value.trim());
  const digits = query.replace(/\D/g, "");
  const matches = customers.filter((c) => normalizeCustomerSearch(c.name).includes(query) ||
    [c.phone, c.customer_doc].some((value) => value.toLowerCase().includes(query) ||
      (digits && !/[a-z]/.test(query) && value.replace(/\D/g, "").includes(digits))));
  renderTable($("#customers-table"), ["Cliente", "Telefone", "Cadastro"], matches.map((c) =>
    [c.name, c.phone || "—", link("Abrir", "#clientes/" + c.id)]), "Nenhum cliente encontrado.");
}

function closeCustomerOptions() {
  highlightedCustomer = -1;
  customerOptions.replaceChildren();
  customerOptions.hidden = true;
  receptionCustomer.setAttribute("aria-expanded", "false");
  receptionCustomer.removeAttribute("aria-activedescendant");
}

function showCustomerOptions() {
  closeCustomerOptions();
  const query = normalizeCustomerSearch(receptionCustomer.value.trim());
  if (!query || receptionForm.elements.customer_id.value) return;
  for (const customer of customers) {
    if (!normalizeCustomerSearch(customer.name).includes(query)) continue;
    const option = node("li", customer.name);
    option.id = "reception-customer-option-" + customer.id;
    option.dataset.customerId = customer.id;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    option.append(node("small", (customer.phone || "Sem telefone") + " · #" + customer.id));
    customerOptions.append(option);
  }
  customerOptions.hidden = !customerOptions.childElementCount;
  receptionCustomer.setAttribute("aria-expanded", String(!customerOptions.hidden));
}

function selectReceptionCustomer(id) {
  const selected = customers.find((c) => String(c.id) === id);
  receptionForm.elements.customer_id.value = selected ? id : "";
  receptionCustomer.value = selected?.name || "";
  receptionForm.elements.phone.readOnly = Boolean(selected);
  receptionForm.elements.phone.value = selected?.phone || "";
  closeCustomerOptions();
}

function initReceptionCustomerSearch() {
  receptionCustomer.addEventListener("input", () => {
    if (receptionForm.elements.customer_id.value) {
      receptionForm.elements.customer_id.value = "";
      receptionForm.elements.phone.readOnly = false;
      receptionForm.elements.phone.value = "";
    }
    showCustomerOptions();
  });
  receptionCustomer.addEventListener("focus", showCustomerOptions);
  receptionCustomer.addEventListener("blur", closeCustomerOptions);
  customerOptions.addEventListener("mousedown", (event) => event.preventDefault());
  customerOptions.addEventListener("click", (event) => {
    const option = event.target.closest("[data-customer-id]");
    if (option) selectReceptionCustomer(option.dataset.customerId);
  });
  receptionCustomer.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !customerOptions.hidden) {
      event.preventDefault();
      closeCustomerOptions();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (customerOptions.hidden) showCustomerOptions();
      if (customerOptions.hidden) return;
      event.preventDefault();
      const options = customerOptions.children;
      const next = event.key === "ArrowDown" ? highlightedCustomer + 1
        : highlightedCustomer < 0 ? options.length - 1 : highlightedCustomer - 1;
      highlightedCustomer = Math.max(0, Math.min(options.length - 1, next));
      for (const [index, option] of [...options].entries()) {
        option.setAttribute("aria-selected", String(index === highlightedCustomer));
      }
      const active = options[highlightedCustomer];
      receptionCustomer.setAttribute("aria-activedescendant", active.id);
      active.scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter" && highlightedCustomer >= 0) {
      event.preventDefault();
      selectReceptionCustomer(customerOptions.children[highlightedCustomer].dataset.customerId);
    }
  });
}

async function loadCustomerPicker(version) {
  const result = await api("/customers");
  if (version !== routeVersion) return;
  customers = result;
  const previous = requestedCustomer || receptionForm.elements.customer_id.value;
  requestedCustomer = null;
  if (previous) selectReceptionCustomer(String(previous));
  else if (document.activeElement === receptionCustomer) showCustomerOptions();
}

async function loadCustomers(id, version) {
  customerForm.hidden = true;
  $("#customer-history").hidden = true;
  const [list, current] = await Promise.all([api("/customers"), id ? api("/customers/" + encodeURIComponent(id)) : null]);
  if (version !== routeVersion) return;
  customers = list;
  editedCustomer = current;
  customerKey = requestKey();
  customerForm.reset();
  notice(customerForm);
  customerForm.hidden = false;
  $("#new-customer").hidden = !current;
  $("#customer-title").textContent = current ? "Editar cliente · #" + current.id : "Novo cliente";
  customerCep?.reset(current?.cep || "");
  if (current) {
    for (const field of ["name", "phone", "customer_doc", "address", "street", "number", "extra", "district", "city", "uf", "ibge"]) {
      if (customerForm.elements[field]) customerForm.elements[field].value = current[field] || "";
    }
    if (current.cep) customerForm.elements.cep.value = formatCep(current.cep);
    renderTable($("#customer-orders"), ["OS", "Equipamento", "Entrada", "Situação"], current.orders.map((o) =>
      [link(orderNumber(o.id), "#ordens/" + o.id), o.equipment, dateText(o.received_on), statusPill(o.stage)]),
      "Este cliente ainda não tem OS.");
    $("#customer-history").hidden = false;
  }
  showCustomers();
}

function renderQuoteProductPicker() {
  const query = normalizeCustomerSearch($("#quote-product-search").value.trim());
  const matches = quoteProducts.filter((p) =>
    normalizeCustomerSearch([p.name, p.sku, "#" + p.id].join(" ")).includes(query));
  renderTable($("#quote-product-table"), ["Produto", "Preço", "Estoque", ""], matches.map((p) => [
    p.name + " · " + (p.sku || "#" + p.id), price(p.price_cents),
    p.stock || "Sem estoque",
    button("Adicionar", () => {
      if (!pickQuoteProduct) return;
      pickQuoteProduct({ product_id: p.id, name: p.name, quantity_milli: 1000, price_cents: p.price_cents });
      quoteProductDialog.close();
    }),
  ]), "Nenhum produto encontrado.");
}

async function openQuoteProductPicker(addProduct) {
  quoteProducts = [];
  pickQuoteProduct = addProduct;
  $("#quote-product-search").value = "";
  $("#quote-product-table").replaceChildren();
  notice(quoteProductDialog, "Carregando catálogo…");
  quoteProductDialog.showModal();
  try {
    const result = await api("/products");
    if (!quoteProductDialog.open || pickQuoteProduct !== addProduct) return;
    quoteProducts = result;
    notice(quoteProductDialog);
    renderQuoteProductPicker();
  } catch (error) {
    if (quoteProductDialog.open && pickQuoteProduct === addProduct) notice(quoteProductDialog, error.message, true);
  }
}

function refreshSalesQuote() {
  const container = $("#sales-quote-items");
  const items = quoteLines(container);
  const totals = quoteLineTotals(container, items);
  const total = totals.includes(null) ? null : totals.reduce((sum, amount) => sum + amount, 0);
  $("#sales-quote-total").textContent = total === null ? "—" : price(total);
  $("#sales-quote-items-empty").hidden = Boolean(items.length);
  $("#add-sales-quote-product").disabled = items.length >= 60;
  renderPaymentPreview(salesQuoteForm, "sales-quote", total);
}

function markSalesQuoteEdited() {
  salesQuoteDirty = true;
  salesQuoteEdits++;
  refreshSalesQuote();
}

function appendSalesQuoteItem(item) {
  appendQuoteLine($("#sales-quote-items"), item, markSalesQuoteEdited, $("#add-sales-quote-product"));
}

function renderSalesQuoteLinks() {
  $("#sales-quote-title").textContent = salesQuote ? "Orçamento OV " + orderNumber(salesQuote.id) : "Novo orçamento";
  const path = "/orcamentos-venda/" + salesQuote?.id;
  const doc = $("#sales-quote-document");
  doc.hidden = !salesQuote;
  doc.href = path;
  const whatsapp = $("#sales-quote-whatsapp");
  whatsapp.hidden = salesQuote?.quote_whatsapp !== "available";
  whatsapp.href = path + "/whatsapp";
}

async function loadSalesQuotes(id, version) {
  const listing = $("#sales-quotes-list");
  listing.hidden = Boolean(id);
  salesQuoteForm.hidden = true;
  if (!id) {
    const entries = await api("/sales-quotes");
    if (version !== routeVersion) return;
    renderTable($("#sales-quotes-table"), ["Orçamento", "Cliente", "Emissão", "Valor", "Ação"], entries.map((entry) => [
      "OV " + orderNumber(entry.id), entry.customer, dateText(entry.issued_on), price(entry.total_cents),
      link("Abrir", "#vendas/orcamentos/" + entry.id),
    ]), "Nenhum orçamento de venda cadastrado.");
    return;
  }
  const [entry, clients] = await Promise.all([
    id === "novo" ? null : api("/sales-quotes/" + encodeURIComponent(id)), api("/customers"),
  ]);
  if (version !== routeVersion) return;
  salesQuote = entry;
  salesQuoteKey = requestKey();
  salesQuoteDirty = false;
  salesQuoteEdits = 0;
  salesQuoteForm.reset();
  notice(salesQuoteForm);
  customers = clients;
  $("#sales-quote-customer").replaceChildren(new Option("Preencher manualmente", ""), ...clients.map((c) =>
    new Option(c.name + " · " + (c.phone || "sem telefone") + " · #" + c.id, c.id)));
  $("#sales-quote-items").replaceChildren();
  if (entry) {
    const doc = entry.document;
    for (const [field, value] of Object.entries({
      customer: entry.customer, phone: entry.phone, customer_doc: doc.customer_doc,
      quote_days: doc.quote_days || "", card_installments: doc.card_installments || "",
      pix_price: doc.pix_price_cents == null ? "" : decimalText(doc.pix_price_cents, 2),
      payment_terms: doc.payment_terms,
    })) salesQuoteForm.elements[field].value = value;
    for (const item of doc.items) appendSalesQuoteItem(item);
  }
  renderSalesQuoteLinks();
  refreshSalesQuote();
  salesQuoteForm.hidden = false;
}

function initSalesQuotes() {
  $("#quote-product-search").addEventListener("input", renderQuoteProductPicker);
  $("#add-order-product").addEventListener("click", () => openQuoteProductPicker((item) => {
    if ($("#order-items").childElementCount >= 60) return;
    addOrderItem(item);
    orderEditVersion++;
    refreshOrderTotal();
  }));
  $("#add-sales-quote-product").addEventListener("click", () => openQuoteProductPicker((item) => {
    if ($("#sales-quote-items").childElementCount >= 60) return;
    appendSalesQuoteItem(item);
    markSalesQuoteEdited();
  }));
  salesQuoteForm.addEventListener("input", (event) => {
    if (event.target.id !== "sales-quote-customer") markSalesQuoteEdited();
  });
  $("#sales-quote-customer").addEventListener("change", (event) => {
    const customer = customers.find((entry) => String(entry.id) === event.target.value);
    if (!customer) return;
    for (const [field, value] of [["customer", customer.name], ["phone", customer.phone], ["customer_doc", customer.customer_doc]]) {
      salesQuoteForm.elements[field].value = value;
    }
    markSalesQuoteEdited();
  });
  for (const selector of ["#sales-quote-document", "#sales-quote-whatsapp"]) {
    $(selector).addEventListener("click", (event) => {
      if (!salesQuoteDirty) return;
      event.preventDefault();
      notice(salesQuoteForm, "Salve as alterações do orçamento antes de continuar.", true);
      $("button[type=submit]", salesQuoteForm).focus();
    });
  }
  handleSubmit(salesQuoteForm, async (data) => {
    const version = routeVersion;
    const edits = salesQuoteEdits;
    const items = quoteLines($("#sales-quote-items"));
    if (!items.length) throw new Error("Adicione pelo menos um produto.");
    if (items.some((item) => !item.quantity_milli || item.quantity_milli % 1000 || item.price_cents === null)) {
      throw new Error("Confira as quantidades e os preços unitários.");
    }
    const pix = data.pix_price.trim();
    const pixPrice = pix ? decimalUnits(pix, 2, 999999999) : null;
    if (pix && pixPrice === null) throw new Error("Informe um valor válido para o Pix.");
    const payload = {
      customer: data.customer, phone: data.phone, customer_doc: data.customer_doc,
      items, discount_cents: 0, card_installments: Number(data.card_installments || 0),
      pix_price_cents: pixPrice, quote_days: Number(data.quote_days || 0), payment_terms: data.payment_terms,
    };
    const saved = salesQuote
      ? await api("/sales-quotes/" + salesQuote.id, "PUT", { ...payload, revision: salesQuote.revision })
      : await api("/sales-quotes", "POST", { ...payload, request_key: salesQuoteKey });
    if (version !== routeVersion) return;
    if (!salesQuote) history.replaceState(null, "", "#vendas/orcamentos/" + saved.id);
    salesQuote = saved;
    salesQuoteDirty = edits !== salesQuoteEdits;
    renderSalesQuoteLinks();
    notice(salesQuoteForm, salesQuoteDirty ? "Orçamento salvo. Há novas alterações para salvar." : "Orçamento salvo.");
  });
}

async function loadHome(version) {
  const summary = $("#home-summary"), ordersPanel = $("#home-orders"), retry = $("#home-retry");
  summary.textContent = "Carregando resumo…"; ordersPanel.textContent = "Carregando ordens…"; retry.hidden = true; retry.disabled = true;
  try {
    const [counts, orders] = await Promise.all([api("/order-stages"), api("/orders?" + new URLSearchParams({q: "", stage: ""}))]);
    if (version !== routeVersion) return;
    const byStage = new Map(counts.map(({stage, count}) => [stage, count]));
    summary.replaceChildren(...queueStages.slice(0, 4).map(([stage, label]) => {
      const card = link("", "#ordens"); card.className = "home-stat card";
      card.append(node("span", label), node("strong", String(byStage.get(stage) ?? 0)));
      card.addEventListener("click", () => { searchForm.elements.q.value = ""; searchForm.elements.stage.value = stage; });
      return card;
    }));
    const recent = orders.slice(0, 5);
    if (!recent.length) ordersPanel.replaceChildren(node("p", "Nenhuma ordem encontrada.", "empty"));
    else renderTable(ordersPanel, ["OS", "Cliente", "Equipamento", "Situação", "Ação"], recent.map(order => [orderNumber(order.id), order.customer, order.equipment, order.stage, link("Abrir", "#ordens/" + order.id)]), "Nenhuma ordem encontrada.");
  } catch (error) {
    if (version !== routeVersion) return;
    summary.textContent = "Resumo indisponível."; ordersPanel.textContent = "Não foi possível carregar as ordens. " + error.message; retry.hidden = false;
  } finally { retry.disabled = false; }
  if (can("fiscal")) {
    try {
      const result = await api("/fiscal/certificado");
      if (version !== routeVersion) return;
      const environment = result.environment;
      const indicator = $("#home-fiscal");
      indicator.hidden = !["producao", "homologacao"].includes(environment);
      indicator.textContent = environment === "homologacao"
        ? "Modo de teste (Homologação) — notas sem validade fiscal"
        : "Valendo (SEFAZ Produção)";
      indicator.classList.toggle("homologation", environment === "homologacao");
    } catch { $("#home-fiscal").hidden = true; }
  }
}

async function route() {
  const version = ++routeVersion;
  const [view, id, detail] = (location.hash.slice(1) || "inicio").split("/");
  if ((["comissoes", "faturamento", "fiscal"].includes(view) && !can(view)) || (view === "entradas" && !can("fiscal"))) {
    location.replace("#recepcao");
    return;
  }
  if (quoteProductDialog.open) quoteProductDialog.close();
  if ($("#sale-dialog").open) $("#sale-dialog").close();
  if ($("#incoming-dialog").open) $("#incoming-dialog").close();
  const screen = ["inicio", "clientes", "ordens", "produtos", "entradas", "vendas", "comissoes", "faturamento", "fiscal"].includes(view)
    && document.getElementById(view) ? view : "recepcao";
  document.querySelectorAll(".screen").forEach((section) => { section.hidden = section.id !== screen; });
  document.querySelectorAll("nav a").forEach((anchor) => {
    if (anchor.hash === (screen === "vendas" ? "#vendas/" + (id || "novo") : screen === "fiscal" && id === "vendas" ? "#fiscal/vendas" : "#" + screen)) anchor.setAttribute("aria-current", "page");
    else anchor.removeAttribute("aria-current");
  });
  const activeLink = document.querySelector('nav a[aria-current="page"]');
  document.querySelectorAll("nav .nav-group").forEach(group => {
    if (group.contains(activeLink)) group.open = true;
  });
  document.querySelectorAll("nav .nav-subgroup").forEach(group => {
    if (group.contains(activeLink)) group.open = true;
  });
  $("#boot-error").hidden = true;
  if (screen !== "fiscal") {
    if ($("#fiscal-setup-dialog").open) $("#fiscal-setup-dialog").close();
    $("#fiscal-setup-saved").hidden = true;
    certificateForm.reset();
    notice(certificateForm);
  }
  if (screen === "ordens") {
    activeOrder = null;
    $("#order-stage-overview").hidden = Boolean(id);
    $("#orders-list").hidden = Boolean(id);
    $("#order-detail").hidden = true;
    notice($("#orders-list"));
  }
  if (screen === "comissoes") {
    activeSeller = null;
    $("#commission-detail").hidden = true;
    commissionPaymentForm.reset();
    notice(commissionPaymentForm);
    commissionPaymentKey = requestKey();
    commissionReceivableForm.reset();
    notice(commissionReceivableForm);
    commissionReceivableKey = requestKey();
  }
  const isSalesQuote = screen === "vendas" && id === "orcamentos";
  if (screen === "vendas") {
    $("#sales-quotes").hidden = !isSalesQuote;
    const salesCounter = $("#sales-counter");
    salesCounter.hidden = isSalesQuote;
    salesCounter.classList.toggle("sales-counter-single", id === "novo" || id === "historico");
    $("#sales-counter").querySelector(".split > .card:first-child").hidden = id === "historico";
    $("#sales-counter").querySelector(".split > .card:last-child").hidden = id === "novo";
    document.querySelectorAll("[data-sales-view]").forEach((a) => {
      if ((a.dataset.salesView === "quotes") === isSalesQuote) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
  }
  if (screen === "produtos") {
    const productScreen = $("#produtos");
    productScreen.classList.toggle("products-create-only", id === "novo");
    editProduct(null);
    if (id === "novo") productForm.elements.name.focus();
  }
  try {
    if (screen === "inicio") {
      await loadHome(version);
    } else if (screen === "recepcao") {
      await Promise.all([refreshReceptionQueue(), loadCustomerPicker(version)]);
    } else if (screen === "clientes") {
      await loadCustomers(id, version);
    } else if (screen === "ordens" && id) {
      const order = await api("/orders/" + encodeURIComponent(id));
      if (version === routeVersion) renderOrder(order, detail === "fiscal" && can("fiscal"));
    } else if (screen === "ordens") {
      await renderOrders(version);
    } else if (screen === "produtos") {
      await loadProducts(version);
      if (version === routeVersion && id && /^\d+$/.test(id)) {
        const target = products.find((p) => String(p.id) === id);
        if (target) editProduct(target);
      }
    } else if (screen === "entradas") {
      await incoming.load(version);
    } else if (isSalesQuote) {
      await loadSalesQuotes(detail, version);
    } else if (screen === "vendas") {
      await Promise.all([loadProducts(version), loadSales(version), loadSellers(version)]);
    } else if (screen === "comissoes") {
      await loadCommissions(id, version);
    } else if (screen === "faturamento") {
      await billing.load(version);
    } else if (screen === "fiscal") {
      const salesNotes = id === "vendas";
      $("#fiscal-settings").hidden = salesNotes;
      $("#fiscal-pending-products").hidden = salesNotes;
      $("#fiscal-transactions-title").textContent = salesNotes ? "Notas das vendas" : "Histórico de transações";
      fiscalTransactionFilters.elements.model.value = salesNotes ? "65" : "";
      fiscalTransactionQuery = values(fiscalTransactionFilters);
      fiscalTransactionPage = 1;
      await Promise.all([
        loadFiscalConfiguration(version),
        loadFiscalTransactions(1, fiscalTransactionQuery),
        salesNotes ? Promise.resolve() : loadPendingFiscalProducts(version),
      ]);
    }
  } catch (error) {
    if (version !== routeVersion) return;
    if (screen === "ordens") {
      $("#orders-list").hidden = false;
      $("#order-stage-overview").hidden = false;
    }
    $("#boot-error").textContent = error.message;
    $("#boot-error").hidden = false;
  }
}

function can(sector) {
  return config.user.permissions.includes(sector);
}

function initAccounts() {
  const dialog = $("#accounts-dialog");
  const edit = $("#account-edit");
  const create = $("#account-create");
  const select = edit.elements.account;
  const checks = [...edit.querySelectorAll("input[type=checkbox]")];
  let accounts = [];
  function selectAccount() {
    const account = accounts.find(entry => String(entry.id) === select.value);
    edit.elements.replacement.value = "";
    const toggle = $("#account-status");
    toggle.dataset.accountAction = account?.disabled ? "enable" : "disable";
    toggle.textContent = account?.disabled ? "Reativar usuário" : "Desativar usuário";
    for (const box of checks) box.checked = account?.permissions.split(" ").includes(box.value) || false;
  }
  function show(list, selected) {
    accounts = list;
    select.replaceChildren(...list.map(entry => new Option(entry.username + (entry.disabled ? " (desativado)" : ""), entry.id)));
    if (selected) select.value = selected;
    edit.hidden = !list.length;
    selectAccount();
  }
  edit.addEventListener("click", async event => {
    const action = event.target.closest("button")?.dataset.accountAction;
    if (!action) return;
    const id = Number(select.value);
    const payload = {id, action};
    if (action === "password") payload.password = edit.elements.replacement.value;
    try {
      show(await api("/accounts", "PUT", payload), id);
      notice(edit, "Conta atualizada.");
    } catch (error) { notice(edit, error.message, true); }
  });
  $("#audit-open").addEventListener("click", async () => {
    const list = $("#audit-list");
    try {
      const records = await api("/accounts/audit");
      list.replaceChildren(...records.map(row => node("p",
        [row.occurred_at + " UTC", row.actor, row.action, row.target, row.result].filter(Boolean).join(" · "))));
      if (!records.length) list.textContent = "Nenhuma operação registrada.";
    } catch (error) { list.textContent = error.message; }
  });
  select.addEventListener("change", selectAccount);
  $("#accounts-open").hidden = false;
  $("#accounts-open").addEventListener("click", async () => {
    dialog.showModal();
    try { show(await api("/accounts")); }
    catch (error) { notice(create, error.message, true); }
  });
  handleSubmit(create, async () => {
    const list = await api("/accounts", "POST", Object.fromEntries(new FormData(create)));
    show(list, list.find(entry => entry.username === create.elements.username.value)?.id);
    create.reset();
    notice(create, "Usuário criado com acesso básico.");
  });
  handleSubmit(edit, async () => {
    const id = Number(select.value);
    show(await api("/accounts", "PUT", {id, permissions: checks.filter(box => box.checked).map(box => box.value)}), id);
    notice(edit, "Permissões salvas.");
  });
}

function init() {
  $("#home-date").textContent = new Intl.DateTimeFormat("pt-BR", {dateStyle: "full"}).format(new Date());
  $("#home-incoming").hidden = !can("fiscal");
  $("#home-retry").addEventListener("click", () => loadHome(routeVersion));
  const menu = $("#menu-toggle"), sidebar = $("#sidebar");
  function closeMenu() { sidebar.classList.remove("menu-open"); menu.setAttribute("aria-expanded", "false"); menu.setAttribute("aria-label", "Abrir menu"); }
  menu.addEventListener("click", () => { const open = sidebar.classList.toggle("menu-open"); menu.setAttribute("aria-expanded", String(open)); menu.setAttribute("aria-label", open ? "Fechar menu" : "Abrir menu"); });
  sidebar.addEventListener("click", event => { if (event.target.closest("a, button")) closeMenu(); });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && sidebar.classList.contains("menu-open")) { closeMenu(); menu.focus(); } });
  if (config.user.admin) initAccounts();
  if (config.user.admin) initFiscalSetup();
  for (const sector of ["comissoes", "faturamento", "fiscal"]) {
    if (!can(sector)) document.querySelectorAll('a[href="#' + sector + '"]').forEach(a => a.hidden = true);
  }
  $("#finance-menu").hidden = !can("faturamento") && !can("comissoes");
  $("#fiscal-menu").hidden = !can("fiscal");
  $(".sale-seller").hidden = !can("comissoes");
  if (!can("fiscal")) document.querySelectorAll(".fiscal-issue").forEach(form => form.closest("details").hidden = true);
  if (can("fiscal")) incoming.init();
  else $('nav a[href="#entradas"]').hidden = true;

  fiscalTransactionFilters.addEventListener("submit", (event) => {
    event.preventDefault();
    void loadFiscalTransactions(1, values(fiscalTransactionFilters));
  });
  $("#fiscal-transaction-prev").addEventListener("click", () => loadFiscalTransactions(fiscalTransactionPage - 1));
  $("#fiscal-transaction-next").addEventListener("click", () => loadFiscalTransactions(fiscalTransactionPage + 1));

  handleSubmit(certificateForm, async ({ certificate, password }) => {
    certificateForm.elements.password.value = "";
    if (!/\.(pfx|p12)$/i.test(certificate.name) || !certificate.size || certificate.size > 1024 * 1024) {
      throw new Error("Selecione um arquivo .pfx ou .p12 de até 1 MB.");
    }
    notice(certificateForm, "Validando o certificado…");
    const pfx = await readCertificateFile(certificate);
    const config = await api("/fiscal/certificado", "POST", { pfx, password });
    ++fiscalRequest;
    certificateForm.reset();
    if (!$("#fiscal").hidden) {
      renderFiscalConfiguration(config);
      notice(certificateForm, "Certificado salvo para as próximas emissões e consultas.");
    }
  });
  const saleIssue = $("#sale-issue");
  for (const field of [saleIssue.elements.integration, saleIssue.elements.pix_type]) {
    field.addEventListener("change", () => syncSalePaymentFields(saleIssue));
  }
  for (const form of document.querySelectorAll(".fiscal-issue")) {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void transmitFiscal(form, "emitir");
    });
    $("[data-consult]", form).addEventListener("click", () => transmitFiscal(form, "consultar"));
  }
  const nfe55 = $("#sale-nfe55");
  nfe55Cep = attachCepLookup(nfe55, {
    cep: "dest_cep",
    street: "dest_street",
    number: "dest_number",
    district: "dest_district",
    city: "dest_city",
    uf: "dest_uf",
    ibge: "dest_ibge",
  }, () => syncNfe55AutoFields(nfe55));
  nfe55.addEventListener("submit", event => {
    event.preventDefault();
    void transmitSaleNfe55(nfe55, "montar");
  });
  $("[data-nfe55-upload] button", nfe55).addEventListener("click", () => transmitSaleNfe55(nfe55, "emitir"));
  nfe55.elements.dest_ind_ie.addEventListener("change", () => {
    syncNfe55DestIe(nfe55);
    syncNfe55AutoFields(nfe55);
  });
  nfe55.elements.dest_uf.addEventListener("input", () => syncNfe55AutoFields(nfe55));
  nfe55.elements.dest_doc.addEventListener("input", () => syncNfe55AutoFields(nfe55));
  nfe55.elements.operation.addEventListener("change", () => { nfe55.elements.operation.dataset.manual = nfe55.elements.operation.value ? "1" : ""; });
  nfe55.elements.final_consumer.addEventListener("change", () => { nfe55.elements.final_consumer.dataset.manual = nfe55.elements.final_consumer.value ? "1" : ""; });
  $("#nfe55-customer-picker")?.addEventListener("change", (event) => {
    const selected = customers.find((c) => String(c.id) === event.target.value);
    if (!selected) return;
    nfe55.elements.dest_doc.value = selected.customer_doc || "";
    nfe55.elements.dest_name.value = selected.name || "";
    nfe55.elements.dest_street.value = selected.street || "";
    nfe55.elements.dest_number.value = selected.number || "";
    nfe55.elements.dest_extra.value = selected.extra || "";
    nfe55.elements.dest_district.value = selected.district || "";
    nfe55.elements.dest_city.value = selected.city || "";
    nfe55.elements.dest_uf.value = selected.uf || "";
    nfe55.elements.dest_ibge.value = selected.ibge || "";
    nfe55Cep.reset(selected.cep || "");
    if (selected.cep) nfe55.elements.dest_cep.value = formatCep(selected.cep);
    syncNfe55AutoFields(nfe55);
  });
  $("#fiscal-apply-safe-defaults")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    if (!confirm("Aplicar padrão seguro (origem=0, GTIN=SEM GTIN, unidade=UN) nos campos vazios dos produtos pendentes? NCM, CEST, CFOP, CSOSN e CST nunca serão preenchidos automaticamente.")) return;
    const section = $("#fiscal-pending-products");
    btn.disabled = true;
    try {
      const result = await api("/fiscal/produtos-padrao-seguro", "POST", { confirm: true });
      await loadPendingFiscalProducts(routeVersion);
      notice(section, result.atualizados + " produto(s) atualizado(s) com padrões seguros.");
    } catch (error) {
      notice(section, error.message, true);
    } finally {
      btn.disabled = false;
    }
  });
  for (const field of [nfe55.elements.integration, nfe55.elements.pix_type]) {
    field.addEventListener("change", () => syncSalePaymentFields(nfe55));
  }
  $("[data-nfe55-consult] button", nfe55).addEventListener("click", () => transmitSaleNfe55(nfe55, "consultar"));
  for (const form of document.querySelectorAll(".fiscal-documents")) {
    handleSubmit(form, async ({ xml }) => {
      const path = form.dataset.path;
      if (!xml.size || xml.size > 1000000) throw new Error("Selecione um arquivo XML de até 1 MB.");
      try {
        const notes = await api(path, "POST", xml);
        if (form.dataset.path === path) {
          form.reset();
          renderFiscalDocuments(form, notes);
          notice(form, "XML vinculado.");
          if (form.id === "sale-fiscal-form" && notes.some(entry => entry.environment === nfe55.dataset.environment)) {
            const environment = nfe55.dataset.environment;
            const state = {state: "vinculada", environment, message: "Esta venda já tem uma nota vinculada neste ambiente."};
            displaySaleNfe55(nfe55, state);
            displayEmission(saleIssue, state);
          }
        }
        refreshFiscalTransactions();
      } catch (error) {
        if (form.dataset.path === path) throw error;
      }
    });
  }
  receptionForm.elements.received_on.value = config.today;
  addOptions(searchForm.elements.stage, config.stages);
  addOptions(orderStageForm.elements.stage, config.stages);
  for (let count = 1; count <= config.quote_card_limit; count++) {
    workForm.elements.card_installments.add(new Option(count + "x sem juros", count));
    salesQuoteForm.elements.card_installments.add(new Option(count + "x sem juros", count));
  }
  initSalesQuotes();
  initOrderOverview();
  $("#catalog-search").addEventListener("input", renderCatalog);
  $("#catalog-stock").addEventListener("change", renderCatalog);
  addOptions(saleForm.elements.payment, config.payments);
  renderCart();
  if (config.network?.url) {
    const address = $("#network-url");
    address.href = config.network.url;
    address.textContent = config.network.url;
    $("#show-network").hidden = false;
    $("#show-network").addEventListener("click", () => $("#network-dialog").showModal());
  }
  {
    $("#leave-network").hidden = false;
    $("#settings-menu").hidden = false;
    $("#leave-network").addEventListener("click", async () => {
      try {
        await api("/logout", "POST", {});
        location.replace("/login");
      } catch (error) {
        $("#boot-error").textContent = error.message;
        $("#boot-error").hidden = false;
      }
    });
  }
  try {
    const saved = JSON.parse(localStorage.getItem("preferencias-etiqueta") || "{}");
    for (const key of ["width", "height", "number"]) {
      if (saved[key]) labelForm.elements[key].value = saved[key];
    }
  } catch {
    labelForm.reset();
  }

  $("#customer-search").addEventListener("input", showCustomers);
  $("#receive-customer").addEventListener("click", () => {
    requestedCustomer = editedCustomer.id;
    location.hash = "recepcao";
  });
  initReceptionCustomerSearch();
  customerCep = attachCepLookup(customerForm, {
    cep: "cep",
    street: "street",
    number: "number",
    district: "district",
    city: "city",
    uf: "uf",
    ibge: "ibge",
  });
  populateTaxProfileSelect();
  handleSubmit(customerForm, async (data) => {
    data.cep = cepDigits(data.cep);
    const current = editedCustomer;
    const version = routeVersion;
    const saved = current
      ? await api("/customers/" + current.id, "PUT", {...data, revision: current.revision})
      : await api("/customers", "POST", {...data, request_key: customerKey});
    if (version !== routeVersion) return;
    if (!current) location.hash = "clientes/" + saved.id;
    else {
      editedCustomer = {...current, ...saved};
      customers = customers.map((c) => c.id === saved.id ? saved : c);
      customerForm.elements.ibge.value = saved.ibge || "";
      customerForm.elements.address.value = saved.address || "";
      showCustomers();
      notice(customerForm, "Cadastro atualizado.");
    }
  });
  handleSubmit(receptionForm, async (data) => {
    if (data.customer_id) data.customer_id = Number(data.customer_id);
    else delete data.customer_id;
    newOrder = await api("/orders", "POST", { ...data, request_key: receptionKey });
    receptionKey = requestKey();
    receptionForm.reset();
    selectReceptionCustomer("");
    receptionForm.elements.received_on.value = today();
    $("#reception-result-title").textContent = "Entrada salva · OS " + orderNumber(newOrder.id);
    $("#new-order").href = "#ordens/" + newOrder.id;
    $("#reception-result").hidden = false;
    if (!$("#recepcao").hidden) {
      void refreshReceptionQueue();
      loadCustomerPicker(routeVersion).catch(() => notice(receptionForm, "Entrada salva. Reabra a recepção para atualizar os clientes.", true));
    }
    if (!$("#recepcao").hidden && !labelDialog.open) {
      $("#new-label").focus();
      openLabel(newOrder);
    }
  });

  $("#new-label").addEventListener("click", () => openLabel(newOrder));
  $("#order-label").addEventListener("click", () => openLabel(activeOrder));
  $("#generate-order-draft").addEventListener("click", requestOrderDraft);
  handleSubmit(draftReviewForm, sendOrderDraft);
  $("#apply-order-draft").addEventListener("click", applyOrderDraft);
  for (const id of ["#order-document", "#order-whatsapp"]) {
    $(id).addEventListener("click", (event) => {
      if (orderEditVersion === savedOrderEditVersion) return;
      event.preventDefault();
      notice(workForm, "Salve as alterações da OS antes de continuar.", true);
      $("button[type=submit]", workForm).focus();
    });
  }
  $("#add-order-item").addEventListener("click", () => {
    addOrderItem();
    orderEditVersion++;
    refreshOrderTotal();
  });
  workForm.addEventListener("input", () => {
    orderEditVersion++;
    updateMaintenanceFields();
    refreshOrderTotal();
  });
  searchForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const version = ++routeVersion;
    syncOrderFilters();
    notice($("#orders-list"));
    try {
      await renderOrders(version);
    } catch (error) {
      if (version === routeVersion) notice($("#orders-list"), error.message, true);
    }
  });
  $("#clear-order-search").addEventListener("click", () => {
    searchForm.reset();
    searchForm.requestSubmit();
  });
  searchForm.elements.stage.addEventListener("change", () => searchForm.requestSubmit());
  searchForm.elements.q.addEventListener("input", syncOrderFilters);
  orderStageForm.elements.stage.addEventListener("change", syncOrderButtons);
  handleSubmit(orderStageForm, async ({ stage }) => {
    const order = activeOrder;
    savingOrder = true;
    syncOrderButtons();
    try {
      const updated = await api("/orders/" + order.id + "/stage", "PUT", { stage, revision: order.revision });
      if (activeOrder === order) {
        activeOrder = updated;
        renderOrderStatus(updated);
        $("#order-issue").dataset.revision = updated.revision;
        notice(orderStageForm, "Situação atualizada.");
      }
    } finally {
      savingOrder = false;
    }
  });
  handleSubmit(workForm, async (data) => {
    const order = activeOrder;
    const version = orderEditVersion;
    const { work_needed, discount, quote_days, phone, pix_price, service_price, card_installments, ...documentData } = data;
    documentData.fiscal_codes = readFiscalCodes(workForm, documentData);
    documentData.items = quoteLines($("#order-items"));
    if (documentData.items.some((item) => !item.name || !item.quantity_milli || item.price_cents === null)) {
      throw new Error("Confira a descrição, a quantidade e o valor unitário dos itens.");
    }
    documentData.discount_cents = decimalUnits(discount.trim() || "0", 2, 999999999);
    if (documentData.discount_cents === null) throw new Error("Informe um desconto válido.");
    documentData.quote_days = Number(quote_days || 0);
    documentData.card_installments = Number(card_installments || 0);
    documentData.service_price_cents = service_price.trim() ? decimalUnits(service_price, 2, 999999999) : null;
    if (service_price.trim() && documentData.service_price_cents === null) throw new Error("Informe um valor válido para o serviço.");
    documentData.pix_price_cents = pix_price.trim() ? decimalUnits(pix_price, 2, 999999999) : null;
    if (pix_price.trim() && documentData.pix_price_cents === null) throw new Error("Informe um valor válido no Pix.");
    savingOrder = true;
    syncOrderButtons();
    try {
      const updated = await api("/orders/" + order.id, "PUT", {
        work_needed, phone, revision: order.revision, document: documentData,
      });
      if (activeOrder === order) {
        activeOrder = updated;
        if (newOrder?.id === updated.id) newOrder = updated;
        savedOrderEditVersion = version;
        openEmission($("#order-issue"), updated, "/orders/" + updated.id + "/fiscal");
        renderQuoteAction(updated);
        $("#order-phone-fact").textContent = updated.phone || "—";
        notice(workForm, "Ordem de serviço salva.");
      }
    } finally {
      savingOrder = false;
    }
  });

  $("#cancel-product").addEventListener("click", () => editProduct(null));
  handleSubmit(productForm, async (data) => {
    data.fiscal_codes = readFiscalCodes(productForm, data);
    const input = data.price.trim().replace(",", ".");
    if (!/^\d{1,7}(\.\d{1,2})?$/.test(input)) throw new Error("Informe um preço válido, por exemplo 19,90.");
    const [whole, decimal = ""] = input.split(".");
    data.price_cents = Number(whole) * 100 + Number(decimal.padEnd(2, "0"));
    data.cost_cents = data.cost.trim() ? decimalUnits(data.cost, 2, 999999999) : null;
    if (data.cost.trim() && data.cost_cents === null) throw new Error("Informe um custo válido, por exemplo 19,90.");
    data.stock = Number(data.stock);
    data.stock_minimum = data.stock_minimum === "" ? null : Number(data.stock_minimum);
    if (activeProduct) {
      data.revision = activeProduct.revision;
      await api("/products/" + activeProduct.id, "PUT", data);
    } else {
      await api("/products", "POST", data);
    }
    editProduct(null);
    notice(productForm, "Produto salvo.");
    try {
      await loadProducts();
    } catch (error) {
      notice(productForm, "Produto salvo. Reabra o catálogo para atualizar a lista.", true);
    }
  });

  saleForm.elements.seller_id.addEventListener("change", renderCart);
  saleForm.elements.discount.addEventListener("input", renderSaleTotals);
  $("#sale-created-emit").addEventListener("click", () => {
    const id = createdSaleId;
    saleCreatedDialog.close();
    if (id !== null) void showSale(id, true);
  });
  $("#sale-created-later").addEventListener("click", () => {
    saleCreatedDialog.close();
  });
  handleSubmit(saleCancelForm, async ({reason}) => {
    const id = saleCancelForm.dataset.saleId;
    const showNotes = saleCancelForm.dataset.showNotes === "yes";
    const request = saleDetailRequest;
    const version = routeVersion;
    await api("/sales/" + id + "/cancelar", "POST", {reason});
    if (version !== routeVersion) return;
    if (request === saleDetailRequest && $("#sale-dialog").open) await showSale(id, showNotes);
    refreshFiscalTransactions();
    await Promise.all([loadSales(version), loadProducts(version)]).catch(() => {
      notice(showNotes ? $("#fiscal-transactions") : saleForm, "Venda cancelada. Reabra a tela para atualizar as listas.");
    });
  });
  itemForm.addEventListener("submit", (event) => {
    event.preventDefault();
    if (saleForm.dataset.saving === "yes") return;
    const data = values(itemForm);
    const id = Number(data.product_id);
    const product = products.find((item) => item.id === id);
    if (!product) return;
    const previous = cart.get(id);
    const quantity = Number(data.quantity) + (previous?.quantity || 0);
    if (quantity > product.stock || quantity > 9999) {
      notice(itemForm, "Quantidade disponível para a venda: " + Math.min(product.stock, 9999), true);
      return;
    }
    if (!cart.has(id) && cart.size === 100) {
      notice(itemForm, "A venda pode conter até 100 produtos diferentes.", true);
      return;
    }
    cart.set(id, {
      product, quantity, rate: previous?.rate ?? config.commission_rates[0].rate,
      negotiated: previous?.negotiated ?? "",
    });
    itemForm.elements.quantity.value = 1;
    notice(itemForm);
    notice(saleForm);
    renderCart();
  });
  handleSubmit(saleForm, async (data) => {
    const { lines, discount, valid } = saleAmounts();
    if (!valid) throw new Error("Confira os preços, quantidades e desconto da venda.");
    saleForm.dataset.saving = "yes";
    try {
      const payload = lines.map(({ product, quantity, rate, unitPrice }) => ({
        product_id: product.id, price_cents: product.price_cents, unit_price_cents: unitPrice,
        quantity, commission_rate: rate,
      }));
      renderCart();
      const sellerId = data.seller_id ? Number(data.seller_id) : null;
      const sold = await api("/sales", "POST", {
        payment: data.payment, seller_id: sellerId, cliente_nome: (data.cliente_nome || "").trim(),
        lines: payload, discount_cents: discount, request_key: saleKey,
      });
      saleKey = requestKey();
      cart.clear();
      saleForm.reset();
      const commission = sold.seller ? " Comissão de " + price(sold.commission_cents) + " registrada." : "";
      notice(saleForm, "Venda " + sold.id + " registrada. Estoque atualizado." + commission);
      try {
        await Promise.all([loadProducts(), loadSales()]);
      } catch {
        notice(saleForm, "Venda registrada. Reabra a tela para atualizar as listas.", true);
      }
      createdSaleId = sold.id;
      if (!saleCreatedDialog.open) saleCreatedDialog.showModal();
    } catch (error) {
      if (error.status === 409) await loadProducts().catch(() => {});
      throw error;
    } finally {
      saleForm.dataset.saving = "";
      renderCart();
    }
  });

  handleSubmit(sellerForm, async (data) => {
    const version = routeVersion;
    const seller = await api("/sellers", "POST", data);
    sellerForm.reset();
    notice(sellerForm, seller.name + " cadastrado.");
    if (version === routeVersion) {
      await loadCommissions(activeSeller?.id, version).catch(() => {
        notice(sellerForm, "Vendedor cadastrado. Reabra Comissões para atualizar a lista.", true);
      });
    }
  });
  handleSubmit(commissionReceivableForm, async (data) => {
    const seller = activeSeller;
    const version = routeVersion;
    const amount = decimalUnits(data.amount, 2, 999999999);
    if (!amount) throw new Error("Informe um valor a receber maior que zero.");
    await api("/commission-reimbursements", "POST", {
      seller_id: seller.id, amount_cents: amount, request_key: commissionReceivableKey,
      description: data.description,
    });
    if (version === routeVersion) {
      commissionReceivableKey = requestKey();
      commissionReceivableForm.reset();
      notice(commissionReceivableForm, "Recebimento de " + price(amount) + " adicionado ao saldo.");
      await loadCommissions(seller.id, version).catch(() => {
        notice(commissionReceivableForm, "Recebimento registrado. Reabra o extrato para atualizar o saldo.", true);
      });
    }
  });
  handleSubmit(commissionPaymentForm, async (data) => {
    const seller = activeSeller;
    const version = routeVersion;
    const amount = decimalUnits(data.amount, 2, 999999999);
    if (!amount) throw new Error("Informe um valor maior que zero.");
    const result = await api("/commission-payments", "POST", {
      seller_id: seller.id, amount_cents: amount, request_key: commissionPaymentKey,
    });
    if (version === routeVersion) {
      commissionPaymentKey = requestKey();
      commissionPaymentForm.reset();
      const message = "Pagamento de " + price(amount) + " registrado.";
      notice(commissionPaymentForm, result.period_id ? message + " Período quitado e fechado." : message);
      await loadCommissions(seller.id, version).then(() => {
        if (result.period_id && version === routeVersion) $("#commission-history").open = true;
      }).catch(() => {
        notice(commissionPaymentForm, message + " Reabra o extrato para atualizar o saldo.", true);
      });
    }
  });
  handleSubmit(commissionSettleForm, async () => {
    const closing = closingCommission;
    const version = routeVersion;
    try {
      await api("/commission-settlements", "POST", closing);
    } catch (error) {
      if (error.status === 409 && version === routeVersion) {
        commissionSettleDialog.close();
        notice(commissionPaymentForm, error.message, true);
        await loadCommissions(closing.seller_id, version).catch(() => {});
        return;
      }
      throw error;
    }
    commissionSettleDialog.close();
    if (version === routeVersion) {
      notice(commissionPaymentForm, "Período fechado. Saldo e vendas comissionadas zerados.");
      await loadCommissions(closing.seller_id, version).then(() => {
        if (version === routeVersion) $("#commission-history").open = true;
      }).catch(() => {
        notice(commissionPaymentForm, "Período fechado. Reabra o extrato para atualizar os totais.", true);
      });
    }
  });
  commissionImportForm.elements.file.addEventListener("change", () => {
    const file = commissionImportForm.elements.file.files[0];
    if (file) commissionImportForm.elements.name.value = file.name.replace(/\.csv$/i, "");
  });
  handleSubmit(commissionImportForm, async ({ name, file }) => {
    if (file.size > 150000) throw new Error("Escolha um CSV de até 150 KB.");
    const version = routeVersion;
    const result = await api("/commission-import", "POST", { name, content: await file.text() });
    commissionImportForm.reset();
    const duplicates = result.already_imported ? " Já importados: " + result.already_imported + "." : "";
    notice(commissionImportForm, "Lançamentos importados: " + result.imported + "." + duplicates);
    if (version === routeVersion) {
      await loadCommissions(activeSeller?.id, version).catch(() => {
        notice(commissionImportForm, "Importação concluída. Reabra Comissões para atualizar a lista.", true);
      });
    }
  });
  handleSubmit(commissionVoidForm, async (data) => {
    const version = routeVersion;
    const result = await api("/commission-entries/" + activeCommissionEntry.id, "PUT", data);
    commissionVoidDialog.close();
    if (version === routeVersion) {
      notice(commissionPaymentForm, "Lançamento estornado.");
      await loadCommissions(result.seller_id, version).catch(() => {
        notice(commissionPaymentForm, "Estorno registrado. Reabra o extrato para atualizar o saldo.", true);
      });
    }
  });

  labelForm.addEventListener("input", renderLabel);
  labelForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (sendingLabel || !renderLabel() || $("button[type=submit]", labelForm).disabled) return;
    const dimensions = labelDimensions();
    const order = labelOrder;
    saveLabelPreferences(dimensions);
    sendingLabel = true;
    renderLabel();
    notice(labelForm, "Enviando a etiqueta para a impressora USB…");
    let error;
    try {
      await api("/orders/" + order.id + "/print", "POST", dimensions);
    } catch (failure) {
      error = failure;
    } finally {
      sendingLabel = false;
      renderLabel();
      if (labelDialog.open && labelOrder === order) {
        notice(labelForm, error ? error.message : "Etiqueta enviada para /dev/usb/lp0.", Boolean(error));
      }
    }
  });
  $("#print-browser").addEventListener("click", () => {
    if (sendingLabel || !renderLabel()) return;
    const dimensions = labelDimensions();
    saveLabelPreferences(dimensions);
    pageSize.textContent = "@page { size: " + dimensions.width + "mm " + dimensions.height + "mm; margin: 0; }";
    $("#print-area").replaceChildren($("#label-preview .label-sheet").cloneNode(true));
    window.print();
  });
  labelDialog.addEventListener("close", () => { $("#print-area").replaceChildren(); });
  window.addEventListener("hashchange", route);
  route();
}

const incoming = (() => {
  const view = $("#entradas");
  const dialog = $("#incoming-dialog");
  const receiptForm = $("#incoming-receive-form");
  const restartReceipt = $("#incoming-restart");
  const lines = $("#incoming-lines");
  const notesPanel = $("#incoming-notes-title").closest("section");
  const syncButton = $("#incoming-sync");
  const keyForm = $("#incoming-key-search");
  const syncPanel = syncButton.closest("section");
  const xmlForm = $("#incoming-xml");
  let catalog = new Map();
  let note;
  let movementKey;
  let loading = 0;
  let opening = 0;
  let syncTimer;
  let issuer;
  let retryAt = 0;
  let syncing = false;

  function manualReceiptStorage() {
    return "loja:entrada-manual:" + config.user.username;
  }

  function showSyncState() {
    clearTimeout(syncTimer);
    const remaining = retryAt * 1000 - Date.now();
    const wait = $("#incoming-sync-wait");
    syncButton.disabled = !issuer || syncing || remaining > 0;
    $("button[type=submit]", keyForm).disabled = !issuer || syncing;
    view.querySelectorAll("[data-incoming-query-key]").forEach(control => { control.disabled = syncButton.disabled; });
    view.querySelectorAll("[data-incoming-science]").forEach(control => { control.disabled = !issuer || syncing; });
    wait.hidden = remaining <= 0;
    if (remaining > 0) {
      wait.textContent = "Próxima consulta em " + time.format(new Date(retryAt * 1000)) + ".";
      syncTimer = setTimeout(showSyncState, remaining);
    }
  }

  async function load(version = routeVersion, showLastQuery = true) {
    const request = ++loading;
    const query = new URLSearchParams(values($("#incoming-search")));
    const result = await api("/entradas?" + query);
    if (version !== routeVersion || request !== loading) return;
    issuer = result.destination;
    retryAt = result.retry_at;
    $("#incoming-issuer").textContent = issuer ? "CNPJ consultado " + issuer
      : "Cadastre o CNPJ do emitente em Fiscal para consultar e importar XML.";
    $("button[type=submit]", xmlForm).disabled = !issuer;
    const last = $("#incoming-last-query");
    last.hidden = !result.last_query;
    if (result.last_query) {
      last.textContent = "Última consulta em " + time.format(new Date(result.last_query.checked_at * 1000)) + ".";
      if (showLastQuery && !syncing) notice(syncPanel, result.last_query.message, result.last_query.failed);
    }
    const states = { resumo: "Somente resumo", disponivel: "XML disponível", cancelada: "Cancelada", denegada: "Denegada" };
    renderTable($("#incoming-notes-table"), ["Fornecedor", "NF-e", "Emissão", "Valor da nota", "Situação", "Ação"], result.notes.map(entry => {
      const supplier = node("span", entry.supplier);
      supplier.append(node("small", entry.supplier_doc, "commission-note"));
      const number = node("span", entry.number);
      number.append(node("small", entry.access_key, "commission-note"));
      const state = entry.receipt_id ? ["Entrada lançada", entry.fiscal_state !== "disponivel" && states[entry.fiscal_state]].filter(Boolean).join(" · ")
        : entry.fiscal_state === "disponivel" ? (entry.verified ? "Verificada na SEFAZ" : "XML importado · A confirmar") : states[entry.fiscal_state];
      let action = "—";
      if (entry.receipt_id) action = button("Ver entrada", () => openReceipt(entry.receipt_id));
      else if (entry.fiscal_state === "disponivel" && !entry.verified) {
        action = button("Verificar na SEFAZ", () => querySupplier(entry.access_key));
        action.dataset.incomingQueryKey = "";
      }
      else if (entry.fiscal_state === "disponivel") action = button("Conferir itens", () => openNote(entry.id));
      else if (entry.has_xml) action = link("Baixar XML", "/api/entradas/notas/" + entry.id + "/xml");
      else if (entry.fiscal_state === "resumo") {
        const consult = button("Consultar XML", () => querySupplier(entry.access_key));
        consult.dataset.incomingQueryKey = "";
        const science = button("Registrar Ciência da Operação", () => acknowledgeSupplier(entry.id));
        science.dataset.incomingScience = "";
        action = node("div", "", "actions");
        action.append(consult, science);
      }
      return [supplier, number, dateText(entry.issued_on), entry.amount_cents == null ? "—" : price(entry.amount_cents), state, action];
    }), "Nenhuma NF-e encontrada.");
    renderTable($("#incoming-receipts-table"), ["Entrada", "Fornecedor", "Data", "Unidades", "Custo registrado", "Ação"], result.receipts.map(entry => {
      const reference = node("span", "Entrada " + entry.id);
      reference.append(node("small", entry.access_key ? "Com chave de NF-e" : "Lançamento manual", "commission-note"));
      const cost = node("span", entry.known_cost_cents == null ? "—" : price(entry.known_cost_cents));
      if (entry.items_without_cost) cost.append(node("small", entry.items_without_cost + " item(ns) sem custo", "commission-note"));
      return [reference, entry.supplier, dateText(entry.received_on), entry.quantity, cost,
        button("Ver itens", () => openReceipt(entry.id))];
    }), "Nenhuma entrada lançada.");
    showSyncState();
  }

  function updateLine(row) {
    const action = $("[data-incoming-action]", row).value;
    const existing = action === "existing", fresh = action === "new", skipped = action === "skip";
    row.querySelectorAll("[data-incoming-existing]").forEach(field => { field.hidden = !existing; });
    row.querySelectorAll("[data-incoming-new]").forEach(field => { field.hidden = !fresh; });
    row.querySelectorAll("[data-incoming-stock]").forEach(field => { field.hidden = skipped; });
    $("[data-incoming-product]", row).required = existing;
    $("[data-incoming-name]", row).required = fresh;
    $("[data-incoming-price]", row).required = fresh;
    $("[data-incoming-quantity]", row).required = !skipped;
  }

  function addLine(item) {
    const row = $("#incoming-line-template").content.firstElementChild.cloneNode(true);
    const action = $("[data-incoming-action]", row);
    $("legend", row).textContent = item ? "Item " + item.line + " · " + item.name : "Produto";
    if (item) {
      row.dataset.line = item.line;
      const info = $("[data-incoming-line-info]", row);
      info.hidden = false;
      info.textContent = [
        item.sku,
        item.qty + " " + item.unit,
        item.ncm ? "NCM " + item.ncm : "",
        item.origem !== "" && item.origem !== undefined ? "Orig. " + item.origem : "",
        item.gtin ? "GTIN " + item.gtin : "",
        item.cest ? "CEST " + item.cest : "",
        item.cost_cents === null ? "Informe o custo unitário" : "Custo no XML " + price(item.cost_cents),
      ].filter(Boolean).join(" · ");
      $("[data-incoming-name]", row).value = item.name.slice(0, 100);
      $("[data-incoming-cost]", row).value = item.cost_cents === null ? "" : decimalText(item.cost_cents, 2);
      if (Number.isInteger(Number(item.qty)) && Number(item.qty) <= 999999) $("[data-incoming-quantity]", row).value = Number(item.qty);
    } else {
      $('option[value="skip"]', action).remove();
      action.value = "existing";
      $("[data-incoming-quantity]", row).value = 1;
      const remove = $("[data-incoming-remove]", row);
      remove.hidden = false;
      remove.addEventListener("click", () => row.remove());
    }
    action.addEventListener("change", () => updateLine(row));
    updateLine(row);
    lines.append(row);
    return row;
  }

  function dialogView(title, info = "") {
    $("#incoming-title").textContent = title;
    $("#incoming-note-info").textContent = info;
    $("#incoming-note-info").hidden = !info;
    $("#incoming-note-assets").hidden = true;
    $("#incoming-receipt-details").hidden = true;
    receiptForm.hidden = true;
    if (!dialog.open) dialog.showModal();
  }

  function fillReceipt(data, products, pendingKey) {
    note = data;
    movementKey = pendingKey || requestKey();
    catalog = new Map(products.map(item => [[item.sku, item.name, "#" + item.id].filter(Boolean).join(" · "), item.id]));
    $("#incoming-catalog-options").replaceChildren(...Array.from(catalog.keys(), label => new Option(label, label)));
    receiptForm.reset();
    notice(receiptForm);
    receiptForm.elements.received_on.value = receiptForm.elements.received_on.max = today();
    receiptForm.querySelectorAll("[data-incoming-manual]").forEach(field => { field.hidden = Boolean(data); });
    receiptForm.elements.supplier.required = !data;
    $("#incoming-add-line").hidden = Boolean(data);
    restartReceipt.hidden = !pendingKey;
    lines.replaceChildren();
    if (data) data.items.forEach(addLine);
    else addLine();
    receiptForm.hidden = false;
    if (pendingKey) notice(receiptForm, "Há uma tentativa sem confirmação. Confira os lançamentos e preencha a mesma entrada para tentar novamente.");
  }

  async function openNote(id = null) {
    const request = ++opening;
    const version = routeVersion;
    try {
      const pendingKey = id === null ? localStorage.getItem(manualReceiptStorage()) : null;
      if (pendingKey) {
        const receipt = await api("/entradas/recebimentos/pendente?request_key=" + encodeURIComponent(pendingKey));
        if (version !== routeVersion || request !== opening) return;
        if (receipt.id !== null) {
          if (localStorage.getItem(manualReceiptStorage()) === pendingKey) localStorage.removeItem(manualReceiptStorage());
          await openReceipt(receipt.id);
          if (!view.hidden) await load();
          return;
        }
      }
      const data = id === null ? null : await api("/entradas/notas/" + id);
      const actionable = !data || (data.fiscal_state === "disponivel" && data.verified && !data.receipt_id);
      const products = actionable ? await api("/products") : [];
      if (version !== routeVersion || request !== opening) return;
      dialogView(data ? "Conferir NF-e " + data.number : "Lançar entrada manual",
        data ? [data.supplier, dateText(data.issued_on), data.access_key].join(" · ") : "");
      if (data?.has_xml) {
        const assets = $("#incoming-note-assets");
        assets.replaceChildren(link("Baixar XML", "/api/entradas/notas/" + id + "/xml"));
        assets.hidden = false;
      }
      if (actionable) fillReceipt(data, products, pendingKey);
      else if (data?.receipt_id) await openReceipt(data.receipt_id);
    } catch (error) {
      if (version === routeVersion && request === opening) notice(notesPanel, error.message, true);
    }
  }

  async function openReceipt(id) {
    const request = ++opening;
    const version = routeVersion;
    try {
      const entry = await api("/entradas/recebimentos/" + id);
      if (request !== opening || version !== routeVersion) return;
      dialogView("Entrada " + entry.id, [entry.supplier, dateText(entry.received_on), entry.access_key].filter(Boolean).join(" · "));
      const details = $("#incoming-receipt-details");
      details.hidden = false;
      renderTable(details, ["Produto", "Quantidade", "Custo unitário"], entry.items.map(item => [
        item.name, item.quantity, item.cost_cents === null ? "—" : price(item.cost_cents),
      ]));
    } catch (error) {
      if (request === opening && version === routeVersion) notice(notesPanel, error.message, true);
    }
  }

  function readLines() {
    return Array.from(lines.children).filter(row => $("[data-incoming-action]", row).value !== "skip").map(row => {
      const action = $("[data-incoming-action]", row).value;
      const enteredCost = $("[data-incoming-cost]", row).value.trim();
      const cost = enteredCost ? decimalUnits(enteredCost, 2, 999999999) : null;
      if (enteredCost && cost === null) throw new Error("Confira o custo por unidade de cada produto.");
      const entry = {quantity: Number($("[data-incoming-quantity]", row).value), cost_cents: cost};
      if (note) entry.line = Number(row.dataset.line);
      if (action === "existing") {
        entry.product_id = catalog.get($("[data-incoming-product]", row).value);
        if (!entry.product_id) throw new Error("Selecione o produto na lista de sugestões do catálogo.");
        entry.update_cost = $("[data-incoming-update]", row).checked;
        entry.update_fiscal = Boolean($("[data-incoming-update-fiscal]", row)?.checked);
        if (entry.update_cost && cost === null) throw new Error("Informe o custo por unidade para atualizar o catálogo.");
      } else {
        entry.name = $("[data-incoming-name]", row).value;
        entry.sku = $("[data-incoming-sku]", row).value;
        entry.price_cents = decimalUnits($("[data-incoming-price]", row).value, 2, 999999999);
        if (!entry.price_cents) throw new Error("Informe o preço de venda de cada novo produto.");
      }
      return entry;
    });
  }

  async function supplierAction(endpoint, payload, pending) {
    if (!issuer || syncing) return;
    syncing = true;
    showSyncState();
    notice(syncPanel, pending);
    try {
      const response = await api(endpoint, "POST", payload);
      notice(syncPanel, response.message, response.failed);
      if (response.note_id) $("#incoming-search").elements.q.value = payload.access_key.replace(/\D/g, "");
      if (response.download_url || response.download_xml) {
        const download = response.download_url ? link("Baixar XML", response.download_url)
          : button("Baixar XML", () => {
            const url = URL.createObjectURL(new Blob([response.download_xml], {type: "application/xml"}));
            const file = link("Baixar XML", url);
            file.download = response.access_key + ".xml";
            file.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
          });
        $(".notice", syncPanel).append(" ", download);
      }
    } catch (error) {
      notice(syncPanel, error.message, true);
    } finally {
      syncing = false;
      if (!view.hidden) await load(routeVersion, false).catch(error => notice(notesPanel, error.message, true));
      showSyncState();
    }
  }

  function querySupplier(accessKey = "") {
    return supplierAction("/entradas/consultar", {access_key: accessKey},
      accessKey ? "Localizando a NF-e pela chave…" : "Consultando NF-e recebidas…");
  }

  function acknowledgeSupplier(noteId) {
    if (!confirm("Registrar Ciência da Operação em produção para esta NF-e? Este é um evento fiscal e não confirma o recebimento da mercadoria.")) return;
    return supplierAction("/entradas/ciencia", {note_id: noteId, confirm: true}, "Registrando Ciência da Operação…");
  }

  function init() {
    $("#incoming-manual").addEventListener("click", () => openNote());
    restartReceipt.addEventListener("click", () => {
      if ($("button[type=submit]", receiptForm).disabled) return;
      if (!confirm("Confira as entradas lançadas antes de descartar esta tentativa. Reiniciar libera uma nova entrada de estoque. Continuar?")) return;
      if (localStorage.getItem(manualReceiptStorage()) === movementKey) localStorage.removeItem(manualReceiptStorage());
      void openNote();
    });
    $("#incoming-add-line").addEventListener("click", () => $("[data-incoming-product]", addLine()).focus());
    $("#incoming-search").addEventListener("submit", (event) => {
      event.preventDefault();
      void load().catch(error => notice(notesPanel, error.message, true));
    });
    handleSubmit(xmlForm, async ({xml}) => {
      if (!xml.size || xml.size > 1000000) throw new Error("Selecione o XML completo de até 1 MB.");
      await api("/entradas/xml", "POST", xml);
      xmlForm.reset();
      notice(xmlForm, "XML importado. Use Verificar na SEFAZ para liberar a conferência dos itens.");
      if (!view.hidden) {
        await load();
      }
    });
    handleSubmit(receiptForm, async (data) => {
      const items = readLines();
      if (!items.length) throw new Error("Selecione pelo menos um item para lançar.");
      const payload = {...data, request_key: movementKey, note_id: note?.id, lines: items};
      const storage = note ? null : manualReceiptStorage();
      if (storage) {
        const pendingKey = localStorage.getItem(storage);
        if (pendingKey && pendingKey !== payload.request_key) {
          throw new Error("Há uma tentativa manual anterior. Feche e reabra o lançamento manual para conferi-la.");
        }
        localStorage.setItem(storage, payload.request_key);
        restartReceipt.hidden = false;
      }
      const result = await api("/entradas/receber", "POST", payload);
      if (storage && localStorage.getItem(storage) === payload.request_key) localStorage.removeItem(storage);
      if (movementKey === payload.request_key) {
        if (result.already_received) await openReceipt(result.id);
        else dialog.close();
      }
      if (!view.hidden) {
        try { await load(); }
        catch (error) { notice(notesPanel, "Entrada " + result.id + " lançada. " + error.message, true); return; }
        notice(notesPanel, "Entrada " + result.id + (result.already_received ? " já estava lançada." : " lançada. Estoque atualizado."));
      }
    });
    syncButton.addEventListener("click", () => querySupplier());
    keyForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void querySupplier(keyForm.elements.access_key.value);
    });
  }

  return {init, load};
})();

const billing = (() => {
  let billingInitialized = false;
  let billingData;
  let billingRequest = 0;
  let billingOrder;
  let billingPayable;
  let billingPayableKey;
  let billingFixedCost;
  const billingAmountLimit = 999999999999999;

  function overdue(entry) {
    return !entry.paid_on && Boolean(entry.due_on) && entry.due_on < today();
  }

  function billingStatus(entry, missing = false) {
    if (missing) return node("span", "A lançar", "billing-status");
    if (entry.paid_on) return node("span", "Pago", "billing-status paid");
    return overdue(entry) ? node("span", "Vencido", "billing-status overdue") : node("span", "Pendente", "billing-status pending");
  }

  function billingDate(entry) {
    if (entry.paid_on) return dateText(entry.paid_on);
    return entry.due_on ? dateText(entry.due_on) : "—";
  }

  function renderBillingOrders() {
    if (!billingData) return;
    const search = $("#billing-order-search").value.trim().toLocaleLowerCase("pt-BR");
    const status = $("#billing-order-status").value;
    const entries = billingData.orders.filter((entry) => {
      const current = entry.paid_on ? "paid" : entry.revision ? "pending" : "new";
      const label = [orderNumber(entry.id), entry.customer, entry.equipment].join(" ").toLocaleLowerCase("pt-BR");
      return (!status || status === current || (status === "overdue" && entry.revision && overdue(entry))) && label.includes(search.replace(/^#/, ""));
    });
    renderTable($("#billing-order-table"), ["OS", "Equipamento e cliente", "Pagamento", "Valor", "Vencimento / pagamento", "Ação"],
      entries.map((entry) => {
        const equipment = node("strong", entry.equipment);
        equipment.append(node("small", entry.customer + " · " + entry.stage, "commission-note"));
        const status = billingStatus(entry, !entry.revision);
        const payment = node("div");
        payment.append(status);
        if (entry.payment) payment.append(node("small", entry.payment, "commission-note"));
        const value = entry.amount_cents !== null ? price(entry.amount_cents) :
          entry.quote_cents !== null ? price(entry.quote_cents) + " · orçamento" : "—";
        return [
          link("#" + orderNumber(entry.id), "#ordens/" + entry.id), equipment, payment, value,
          billingDate(entry), button(entry.revision ? "Editar pagamento" : "Lançar pagamento", () => openBillingOrder(entry)),
        ];
      }), "Nenhuma OS encontrada para esse filtro.");
  }

  function renderBillingPayables() {
    if (!billingData) return;
    const category = $("#billing-payable-category").value;
    const status = $("#billing-payable-status").value;
    const modality = $("#billing-payable-modality").value;
    const entries = billingData.payables.filter((entry) =>
      (!category || category === entry.category) && (!status || status === (entry.paid_on ? "paid" : "pending") || (status === "overdue" && overdue(entry))) &&
      (!modality || modality === (entry.fixed_cost_id ? "fixed" : "one_off")));
    renderTable($("#billing-payable-table"), ["Categoria", "Descrição", "Pagamento", "Valor", "Vencimento / pagamento", "Ação"],
      entries.map((entry) => {
        const details = node("strong", entry.employee || entry.description);
        if (entry.employee) {
          const reference = entry.competence.split("-").reverse().join("/");
          details.append(node("small", [reference, entry.description].filter(Boolean).join(" · "), "commission-note"));
        }
        const kind = node("span", entry.category === "salary" ? "Salário" : "Conta");
        if (entry.fixed_cost_id) kind.append(node("small", "Custo fixo mensal", "commission-note"));
        return [kind, details, billingStatus(entry),
          price(entry.amount_cents), billingDate(entry), button("Editar", () => openBillingPayable(entry))];
      }), "Nenhuma despesa encontrada para esse filtro.");
  }

  function renderFixedCosts(plans) {
    renderTable($("#billing-fixed-table"), ["Categoria", "Descrição", "Valor mensal", "Dia do vencimento", "Ação"],
      plans.map((plan) => [
        plan.category === "salary" ? "Salário" : "Conta", plan.employee || plan.description,
        price(plan.amount_cents), plan.due_day, button("Editar recorrência", () => openFixedCost(plan)),
      ]), "Nenhum custo fixo mensal ativo.");
  }

  function renderBillingProducts(products) {
    renderTable($("#billing-product-table"), ["Produto", "Qtd.", "Venda líquida", "Comissão", "Valor após comissão", "Custo total", "Margem"],
      products.map((product) => {
        const missing = product.unknown_quantity;
        const coverage = (value, empty) => {
          if (value === null) return empty;
          const detail = node("span", price(value));
          if (missing) detail.append(node("small", missing + " un. sem custo", "commission-note"));
          return detail;
        };
        return [product.name, product.quantity, price(product.sales_cents), price(product.commission_cents),
          price(product.after_commission_cents), coverage(product.known_cost_cents, "Sem custo na venda"),
          coverage(product.known_margin_cents, "Sem custo para calcular")];
      }), "Nenhum produto vendido nesse mês.");
  }

  function renderBillingSummary(summary) {
    const revenue = summary.sales_cents + summary.orders_paid_cents;
    const paid = summary.bills_paid_cents + summary.salaries_paid_cents + summary.commission_paid_cents;
    const cards = [
      ["Total recebido no mês", revenue], ["Total pago no mês", paid],
      ["A receber em OS", summary.orders_due_cents], ["Despesas a pagar", summary.payables_due_cents],
    ];
    $("#billing-summary").replaceChildren(...cards.map(([label, amount]) => {
      const card = node("div");
      card.append(node("span", label), node("strong", price(amount)));
      return card;
    }));
    const totals = [
      ["Vendas de balcão", summary.sales_cents], ["Pagamentos de OS", summary.orders_paid_cents],
      ["Contas pagas", summary.bills_paid_cents], ["Salários pagos", summary.salaries_paid_cents],
      ["Comissões pagas", summary.commission_paid_cents], ["Saldo das movimentações registradas", revenue - paid],
    ];
    $("#billing-cash").replaceChildren(...totals.map(([label, amount]) => {
      const row = node("div");
      row.append(node("dt", label), node("dd", price(amount)));
      return row;
    }));
  }

  async function loadBilling(version = routeVersion) {
    if (!billingInitialized) {
      initBilling();
      billingInitialized = true;
    }
    const month = $("#billing-month").value;
    const request = ++billingRequest;
    const content = $("#billing-content");
    content.hidden = true;
    notice($("#faturamento"));
    try {
      const data = await api("/billing?month=" + encodeURIComponent(month));
      if (version !== routeVersion || request !== billingRequest) return false;
      billingData = data;
      renderBillingSummary(data.summary);
      renderBillingOrders();
      renderBillingProducts(data.products);
      renderBillingPayables();
      renderFixedCosts(data.fixed_costs || []);
      renderTable($("#billing-commission-table"), ["Vendedor", "Saldo a pagar", "Ação"],
        data.sellers.map((seller) => [seller.name, price(seller.balance_cents), link("Extrato", "#comissoes/" + seller.id)]),
        "Nenhuma comissão a pagar.");
      $("#billing-employees").textContent = data.employees.map((employee) => employee.name).join(", ") ||
        "Cadastre um funcionário para lançar o salário.";
      content.hidden = false;
      return true;
    } catch (error) {
      if (version !== routeVersion || request !== billingRequest) return false;
      throw error;
    }
  }

  function billingDecimal(cents) {
    return cents == null ? "" : (cents / 100).toFixed(2).replace(".", ",");
  }

  function billingAmount(value) {
    const amount = decimalUnits(value, 2, billingAmountLimit, 13);
    if (!amount) throw new Error("Informe um valor maior que zero, por exemplo 150,00.");
    return amount;
  }

  function syncBillingStatus(form) {
    const paid = form.elements.status.value === "paid";
    for (const label of form.querySelectorAll("[data-paid]")) {
      label.hidden = !paid;
      const control = $("input, select", label);
      control.required = paid;
      control.disabled = !paid;
    }
  }

  function openBillingOrder(entry) {
    billingOrder = entry;
    const form = $("#billing-order-form");
    form.reset();
    notice(form);
    $("#billing-order-title").textContent = "Pagamento da OS #" + orderNumber(entry.id);
    $("#billing-order-info").textContent = [entry.equipment, entry.customer].join(" · ");
    form.elements.amount.value = billingDecimal(entry.amount_cents ?? entry.quote_cents);
    form.elements.due_on.value = entry.due_on || "";
    form.elements.paid_on.max = today();
    form.elements.paid_on.value = entry.paid_on || today();
    form.elements.payment.value = entry.payment || "";
    form.elements.status.value = entry.paid_on ? "paid" : "pending";
    syncBillingStatus(form);
    $("#billing-order-dialog").showModal();
  }

  function syncPayableCategory(form) {
    const salary = form.elements.category.value === "salary";
    const linked = Boolean(billingPayable?.fixed_cost_id);
    for (const label of form.querySelectorAll("[data-salary]")) {
      label.hidden = !salary;
      const control = $("input, select", label);
      control.required = salary;
      control.disabled = !salary || linked;
    }
    form.elements.description.required = !salary;
    $("#billing-description-label").textContent = salary ? "Descrição (opcional)" : "Descrição";
  }

  function syncPayableModality(form) {
    const first = form.elements.modality.value === "fixed" && !billingPayable?.fixed_cost_id;
    $("#billing-due-label").textContent = first ? "Primeiro vencimento" : "Vencimento";
    $("#billing-fixed-help").hidden = !first;
  }

  function openBillingPayable(entry) {
    billingPayable = entry;
    billingPayableKey = requestKey();
    const form = $("#billing-payable-form");
    form.reset();
    notice(form);
    $("#billing-payable-title").textContent = entry ? "Editar despesa" : "Nova despesa";
    const employee = form.elements.employee_id;
    employee.replaceChildren(new Option(billingData.employees.length ? "Selecione" : "Cadastre um funcionário primeiro", ""));
    for (const person of billingData.employees) employee.add(new Option(person.name, person.id));
    if (entry?.employee_id) employee.value = entry.employee_id;
    form.elements.category.value = entry?.category || "bill";
    form.elements.category.disabled = Boolean(entry?.fixed_cost_id);
    form.elements.modality.value = entry?.fixed_cost_id ? "fixed" : "one_off";
    form.elements.modality.disabled = Boolean(entry?.fixed_cost_id);
    form.elements.description.value = entry?.description || "";
    form.elements.competence.value = entry?.competence || $("#billing-month").value;
    form.elements.amount.value = billingDecimal(entry?.amount_cents);
    form.elements.due_on.value = entry?.due_on || today();
    form.elements.paid_on.max = today();
    form.elements.paid_on.value = entry?.paid_on || today();
    form.elements.status.value = entry?.paid_on ? "paid" : "pending";
    syncPayableCategory(form);
    syncPayableModality(form);
    syncBillingStatus(form);
    $("#billing-payable-dialog").showModal();
  }

  function openFixedCost(plan) {
    billingFixedCost = plan;
    const form = $("#billing-fixed-form");
    form.reset();
    notice(form);
    $("#billing-fixed-info").textContent = plan.employee ? "Salário de " + plan.employee : plan.description;
    form.elements.description.value = plan.description;
    form.elements.description.required = plan.category === "bill";
    $("#billing-fixed-description-label").textContent = plan.category === "bill" ? "Descrição" : "Descrição (opcional)";
    form.elements.amount.value = billingDecimal(plan.amount_cents);
    form.elements.due_day.value = plan.due_day;
    $("#billing-fixed-dialog").showModal();
  }

  async function finishBillingEdit(dialog, message, version) {
    dialog.close();
    if (version !== routeVersion) return;
    try {
      if (await loadBilling(version)) notice($("#faturamento"), message);
    } catch {
      if (version === routeVersion) notice($("#faturamento"), message + " Atualize a página para recarregar os dados.", true);
    }
  }

  function initBilling() {
    const month = $("#billing-month");
    month.value = config.today.slice(0, 7);
    month.addEventListener("change", () => {
      if (!month.value) {
        notice($("#faturamento"), "Selecione um mês.", true);
        return;
      }
      loadBilling().catch((error) => notice($("#faturamento"), error.message, true));
    });
    const views = [...$("#billing-views").querySelectorAll("button")];
    for (const view of views) {
      view.addEventListener("click", () => {
        for (const tab of views) {
          tab.setAttribute("aria-pressed", String(tab === view));
          document.getElementById(tab.dataset.panel).hidden = tab !== view;
        }
      });
    }
    $("#billing-order-search").addEventListener("input", renderBillingOrders);
    $("#billing-order-status").addEventListener("change", renderBillingOrders);
    $("#billing-payable-category").addEventListener("change", renderBillingPayables);
    $("#billing-payable-status").addEventListener("change", renderBillingPayables);
    $("#billing-payable-modality").addEventListener("change", renderBillingPayables);
    $("#billing-new-payable").addEventListener("click", () => openBillingPayable(null));
    const orderForm = $("#billing-order-form");
    const payableForm = $("#billing-payable-form");
    const employeeForm = $("#billing-employee-form");
    addOptions(orderForm.elements.payment, config.payments);
    for (const form of [orderForm, payableForm]) {
      form.elements.status.addEventListener("change", () => syncBillingStatus(form));
    }
    payableForm.elements.category.addEventListener("change", () => syncPayableCategory(payableForm));
    payableForm.elements.modality.addEventListener("change", () => syncPayableModality(payableForm));

    const employeeDialog = $("#billing-employee-dialog");
    $("#billing-new-employee").addEventListener("click", () => {
      employeeForm.reset();
      notice(employeeForm);
      employeeDialog.showModal();
    });
    handleSubmit(employeeForm, async (data) => {
      const version = routeVersion;
      await api("/employees", "POST", data);
      await finishBillingEdit(employeeDialog, "Cadastro do funcionário salvo.", version);
    });
    handleSubmit(orderForm, async (data) => {
      const version = routeVersion;
      await api("/orders/" + billingOrder.id + "/charge", "PUT", {
        revision: billingOrder.revision, amount_cents: billingAmount(data.amount),
        due_on: data.due_on || null, paid_on: data.paid_on || null, payment: data.payment,
      });
      await finishBillingEdit($("#billing-order-dialog"), "Pagamento da OS salvo.", version);
    });
    handleSubmit(payableForm, async (data) => {
      const version = routeVersion;
      const entry = billingPayable;
      await api(entry ? "/payables/" + entry.id : "/payables", entry ? "PUT" : "POST", {
        ...data, category: data.category ?? entry?.category,
        employee_id: data.employee_id ? Number(data.employee_id) : entry?.fixed_cost_id ? entry.employee_id : null,
        competence: data.competence ?? entry?.competence,
        revision: entry?.revision, request_key: billingPayableKey,
        amount_cents: billingAmount(data.amount), paid_on: data.paid_on || null,
      });
      await finishBillingEdit($("#billing-payable-dialog"), "Despesa salva.", version);
    });
    handleSubmit($("#billing-fixed-form"), async (data) => {
      const version = routeVersion;
      const plan = billingFixedCost;
      await api("/fixed-costs/" + plan.id, "PUT", {
        ...data, revision: plan.revision, amount_cents: billingAmount(data.amount), due_day: Number(data.due_day),
      });
      await finishBillingEdit($("#billing-fixed-dialog"),
        data.status === "ended" ? "Recorrência encerrada." : "Custo fixo atualizado.", version);
    });
  }

  return { load: loadBilling };
})();

api("/config").then((result) => {
  config = result;
  init();
}).catch((error) => {
  $("#boot-error").textContent = "Não foi possível abrir o sistema. " + error.message;
  $("#boot-error").hidden = false;
});

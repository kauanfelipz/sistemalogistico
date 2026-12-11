"use strict";

const $ = (selector, parent = document) => parent.querySelector(selector);
const receptionForm = $("#reception-form");
const workForm = $("#work-form");
const orderStageForm = $("#order-stage-form");
const searchForm = $("#order-search");
const productForm = $("#product-form");
const itemForm = $("#sale-item-form");
const saleForm = $("#sale-form");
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
  if (body) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api" + path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error);
    error.status = response.status;
    throw error;
  }
  return result;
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

function renderOrder(order) {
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
  $("#order-items").replaceChildren();
  for (const item of documentData.items || []) addOrderItem(item);
  updateMaintenanceFields();
  refreshOrderTotal();
  notice(workForm);
  $("#orders-list").hidden = true;
  $("#order-detail").hidden = false;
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
  draftFeedback("Gerando rascunho com o Gemini…");
  try {
    const draft = await api("/orders/" + id + "/draft", "POST", inputs);
    if (version !== routeVersion) return;
    if (JSON.stringify(inputs) !== JSON.stringify(draftInputs())) {
      draftFeedback("Os dados mudaram durante a geração. Gere o rascunho novamente.", true);
      return;
    }
    orderDraft = { draft, inputs, id };
    $("#draft-diagnosis").textContent = draft.diagnosis;
    $("#draft-service").textContent = draft.work_needed;
    draftFeedback();
    orderDraftDialog.showModal();
  } catch (error) {
    if (version === routeVersion) draftFeedback(error.message, true);
  } finally {
    button.disabled = false;
  }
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
  const row = node("div", undefined, "order-item");
  const name = node("textarea");
  name.maxLength = 350;
  name.rows = 2;
  name.value = item?.name || "";
  name.required = true;
  const quantity = node("input");
  quantity.inputMode = "decimal";
  quantity.maxLength = 8;
  quantity.required = true;
  quantity.value = item ? decimalText(item.quantity_milli, 3).replace(/0+$/, "").replace(/,$/, "") : "1";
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
    orderEditVersion++;
    refreshOrderTotal();
    (next ? $("textarea", next) : $("#add-order-item")).focus();
  }));
  $("#order-items").append(row);
  if (!item) name.focus();
}

function orderItems() {
  return [...$("#order-items").children].map((row) => {
    const [quantity, unit] = row.querySelectorAll("input");
    const quantity_milli = decimalUnits(quantity.value, 3, 9999999);
    const price_cents = decimalUnits(unit.value, 2, 999999999);
    return { name: $("textarea", row).value.trim(), quantity_milli, price_cents };
  });
}

function refreshOrderTotal() {
  const items = orderItems();
  const amounts = items.map((item) => {
    if (!(item.quantity_milli > 0) || item.price_cents === null) return null;
    const whole = Math.floor(item.quantity_milli / 1000) * item.price_cents;
    const fraction = Math.floor(((item.quantity_milli % 1000) * item.price_cents + 500) / 1000);
    return whole + fraction;
  });
  $("#order-items").querySelectorAll(".order-item-subtotal").forEach((output, index) => {
    output.textContent = amounts[index] === null ? "—" : price(amounts[index]);
  });
  const discount = decimalUnits(workForm.elements.discount.value.trim() || "0", 2, 999999999);
  const servicePrice = decimalUnits(workForm.elements.service_price.value.trim() || "0", 2, 999999999);
  const subtotal = servicePrice !== null && amounts.every((amount) => amount !== null)
    ? amounts.reduce((sum, amount) => sum + amount, servicePrice) : null;
  const total = subtotal !== null && discount !== null && discount <= subtotal ? subtotal - discount : null;
  $("#order-items-empty").hidden = Boolean(items.length);
  $("#add-order-item").disabled = items.length >= 60;
  $("#order-subtotal").textContent = subtotal === null ? "—" : price(subtotal);
  $("#order-total").textContent = total === null ? "—" : price(total);
  renderPaymentPreview(total);
}

function renderPaymentPreview(total) {
  const installments = Number(workForm.elements.card_installments.value);
  let card = "";
  if (installments && total > 0) {
    const amount = Math.floor(total / installments);
    const remainder = total % installments;
    card = (installments - remainder) + "x de " + price(amount);
    if (remainder) card += " + " + remainder + "x de " + price(amount + 1);
  }
  $("#order-card-preview").textContent = card;
  const input = workForm.elements.pix_price.value.trim();
  const pix = input ? decimalUnits(input, 2, 999999999) : null;
  const invalid = Boolean(input) && (pix === null || (total !== null && pix > total));
  const preview = $("#order-pix-preview");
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

async function loadProducts(version = routeVersion) {
  const result = await api("/products");
  if (version !== routeVersion) return;
  products = result;
  renderTable($("#products-table"), ["Código", "Produto", "Preço", "Estoque", "Ação"],
    products.map((product) => [
      product.sku || "#" + product.id, product.name, price(product.price_cents), product.stock,
      button("Editar", () => editProduct(product)),
    ]), "Cadastre o primeiro produto da loja.");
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
  $("#product-title").textContent = product ? "Editar produto" : "Novo produto";
  $("#cancel-product").hidden = !product;
  if (product) {
    for (const key of ["sku", "name", "stock", "condition", "description"]) {
      productForm.elements[key].value = product[key];
    }
    productForm.elements.price.value = (product.price_cents / 100).toFixed(2).replace(".", ",");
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

async function showSale(id) {
  const version = routeVersion;
  try {
    const sale = await api("/sales/" + id);
    if (version !== routeVersion) return;
    $("#sale-title").textContent = "Venda " + sale.id;
    const info = [time.format(new Date(sale.sold_at)), sale.payment, price(sale.total_cents)];
    if (sale.discount_cents) info.push("Desconto na venda " + price(sale.discount_cents));
    if (sale.seller) info.push(sale.seller, "Comissão " + price(sale.commission_cents));
    $("#sale-info").textContent = info.join(" · ");
    const headings = ["Produto", "Qtd.", "Valor unitário", "Total do item"];
    if (sale.seller) headings.push("Comissão");
    renderTable($("#sale-lines"), headings, sale.lines.map((item) => {
      const unit = node("span", price(item.price_cents));
      if (item.catalog_price_cents > item.price_cents) {
        unit.append(node("small", "Catálogo " + price(item.catalog_price_cents), "commission-note"));
      }
      const row = [item.name + " · " + item.sku, item.quantity, unit,
        price(item.price_cents * item.quantity - item.discount_cents)];
      if (sale.seller) row.push(item.voided_at ? "Estornada" : item.rate + "% · " + price(item.commission_cents));
      return row;
    }));
    if (!$("#sale-dialog").open) $("#sale-dialog").showModal();
  } catch (error) {
    if (version === routeVersion) notice(saleForm, error.message, true);
  }
}

async function loadSales(version = routeVersion) {
  const sales = await api("/sales");
  if (version !== routeVersion) return;
  renderTable($("#sales-table"), ["Venda", "Data", "Vendedor", "Total", "Ação"],
    sales.map((sale) => [
      sale.id, time.format(new Date(sale.sold_at)), sale.seller || "—", price(sale.total_cents),
      button("Detalhes", () => showSale(sale.id)),
    ]), "Nenhuma venda registrada.");
}

async function loadSellers(version = routeVersion) {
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

async function route() {
  const version = ++routeVersion;
  const [view, id] = location.hash.slice(1).split("/");
  const screen = ["ordens", "produtos", "vendas", "comissoes"].includes(view) ? view : "recepcao";
  document.querySelectorAll(".screen").forEach((section) => { section.hidden = section.id !== screen; });
  document.querySelectorAll("nav a").forEach((anchor) => {
    if (anchor.hash === "#" + screen) anchor.setAttribute("aria-current", "page");
    else anchor.removeAttribute("aria-current");
  });
  $("#boot-error").hidden = true;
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
  try {
    if (screen === "ordens" && id) {
      const order = await api("/orders/" + encodeURIComponent(id));
      if (version === routeVersion) renderOrder(order);
    } else if (screen === "ordens") {
      await renderOrders(version);
    } else if (screen === "produtos") {
      await loadProducts(version);
    } else if (screen === "vendas") {
      await Promise.all([loadProducts(version), loadSales(version), loadSellers(version)]);
    } else if (screen === "comissoes") {
      await loadCommissions(id, version);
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

function init() {
  receptionForm.elements.received_on.value = config.today;
  addOptions(searchForm.elements.stage, config.stages);
  addOptions(orderStageForm.elements.stage, config.stages);
  for (let count = 1; count <= config.quote_card_limit; count++) {
    workForm.elements.card_installments.add(new Option(count + "x sem juros", count));
  }
  initOrderOverview();
  addOptions(saleForm.elements.payment, config.payments);
  renderCart();
  if (config.network?.url) {
    const address = $("#network-url");
    address.href = config.network.url;
    address.textContent = config.network.url;
    $("#network-code").textContent = config.network.code;
    $("#show-network").hidden = false;
    $("#show-network").addEventListener("click", () => $("#network-dialog").showModal());
  } else if (config.network?.remote) {
    $("#leave-network").hidden = false;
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

  handleSubmit(receptionForm, async (data) => {
    newOrder = await api("/orders", "POST", { ...data, request_key: receptionKey });
    receptionKey = requestKey();
    receptionForm.reset();
    receptionForm.elements.received_on.value = today();
    $("#reception-result-title").textContent = "Entrada salva · OS " + orderNumber(newOrder.id);
    $("#new-order").href = "#ordens/" + newOrder.id;
    $("#reception-result").hidden = false;
    if (!$("#recepcao").hidden && !labelDialog.open) {
      $("#new-label").focus();
      openLabel(newOrder);
    }
  });

  $("#new-label").addEventListener("click", () => openLabel(newOrder));
  $("#order-label").addEventListener("click", () => openLabel(activeOrder));
  $("#generate-order-draft").addEventListener("click", requestOrderDraft);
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
    documentData.items = orderItems();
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
    const input = data.price.trim().replace(",", ".");
    if (!/^\d{1,7}(\.\d{1,2})?$/.test(input)) throw new Error("Informe um preço válido, por exemplo 19,90.");
    const [whole, decimal = ""] = input.split(".");
    data.price_cents = Number(whole) * 100 + Number(decimal.padEnd(2, "0"));
    data.stock = Number(data.stock);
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
        payment: data.payment, seller_id: sellerId, lines: payload, discount_cents: discount, request_key: saleKey,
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

api("/config").then((result) => {
  config = result;
  init();
}).catch((error) => {
  $("#boot-error").textContent = "Não foi possível abrir o sistema. " + error.message;
  $("#boot-error").hidden = false;
});

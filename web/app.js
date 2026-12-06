const $ = (id) => document.getElementById(id);
const API = location.port === "5000" ? "/api" : `http://${location.hostname}:5000/api`;
const eur = new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" });
const money = (cents) => eur.format(cents / 100);
const monthFormat = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
const dateFormat = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const queue = [];
let current = null;
let reviewMode = "scan";
let previewUrl = null;
let batchSize = 0;
let historyRequest = 0;
let historyLoading = false;
let deletingReceipts = false;
let viewedMonth = currentMonth();
let monthView = true;
let filters = new URLSearchParams();

function currentMonth() {
  const today = new Date();
  return today.getFullYear() + "-" + String(today.getMonth() + 1).padStart(2, "0");
}

function monthDate(month) {
  return new Date(month + "-01T00:00:00Z");
}

function shiftMonth(month, offset) {
  const date = monthDate(month);
  date.setUTCMonth(date.getUTCMonth() + offset);
  return date.toISOString().slice(0, 7);
}

function showMonth(month) {
  viewedMonth = month;
  monthView = true;
  const lastDay = monthDate(shiftMonth(month, 1));
  lastDay.setUTCDate(0);
  $("start").value = month + "-01";
  $("end").value = lastDay.toISOString().slice(0, 10);
  applyFilters();
}

function applyFilters() {
  filters = new URLSearchParams();
  for (const field of ["start", "end"]) {
    if ($(field).value) filters.set(field, $(field).value);
  }
  $("current-month").textContent = monthView ? monthFormat.format(monthDate(viewedMonth)) : "This month";
  $("range-label").textContent = monthView ? monthFormat.format(monthDate(viewedMonth)) :
    filters.size ? "Custom date range" : "All dates";
  loadHistory();
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(API + path, options);
  } catch {
    throw new Error("Cannot reach Flask. Start app.py and open Live Server on port 5500.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(body.error || "The server could not complete the request.");
  }
  return body;
}

function asCents(input) {
  return input.value === "" || !input.validity.valid ? null : Math.round(input.valueAsNumber * 100);
}

function itemSum() {
  let sum = 0;
  for (const input of $("draft-items").querySelectorAll(".price")) {
    const cents = asCents(input);
    if (cents === null) return null;
    sum += cents;
  }
  return sum;
}

function showItemSum() {
  const sum = itemSum();
  const total = asCents($("paid"));
  $("items-total").textContent = sum === null ? "" : "Item sum: " + money(sum);
  if (sum !== null && total !== null && sum !== total) {
    $("items-total").textContent += ". Check the difference against discounts, tax, or missed items.";
  }
  $("use-item-total").disabled = sum === null || $("draft-items").rows.length === 0;
}

function addItem(item, focus = false) {
  const row = $("item-row").content.firstElementChild.cloneNode(true);
  const name = row.querySelector(".name");
  name.value = item?.name || "";
  row.querySelector(".price").value = item ? (item.price_cents / 100).toFixed(2) : "";
  row.querySelector(".remove").addEventListener("click", () => {
    row.remove();
    showItemSum();
  });
  $("draft-items").append(row);
  showItemSum();
  if (focus) name.focus();
}

function setUploadBusy(busy) {
  $("images").disabled = busy;
  $("scan-button").disabled = busy;
  $("manual-add").disabled = busy;
  for (const button of $("history").querySelectorAll(".receipt-edit")) {
    button.disabled = busy;
  }
}

function setReceiptPreview(file = null) {
  const photo = $("receipt-photo");
  const preview = $("receipt-preview");
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = file ? URL.createObjectURL(file) : null;
  if (previewUrl) photo.src = previewUrl;
  else photo.removeAttribute("src");
  preview.hidden = !previewUrl;
  preview.open = Boolean(previewUrl);
}

function showReceiptForm(receipt) {
  const scanning = reviewMode === "scan";
  const manual = reviewMode === "manual";
  const warnings = scanning ? receipt.scan_warnings || [] : [];
  $("review-instructions").textContent = manual
    ? "Enter the items and their prices. Leave the amount paid blank to use the item sum."
    : "Check the date, final prices and amount paid before saving.";
  $("scan-warning").textContent = warnings.join(" ");
  $("scan-warning").hidden = !warnings.length;
  $("receipt-name").textContent = receipt.source_name;
  $("purchase-date").value = receipt.date;
  $("paid").required = !manual;
  $("paid").value = receipt.paid_cents === null ? "" : (receipt.paid_cents / 100).toFixed(2);
  $("draft-items").replaceChildren();
  receipt.items.forEach((item) => addItem(item));
  if (!receipt.items.length) addItem();
  $("ocr-details").hidden = !scanning;
  $("raw-text").textContent = scanning ? receipt.raw_text || "No text detected." : "";
  $("review-status").textContent = "";
  $("skip").textContent = scanning ? "Skip receipt" : "Cancel";
  $("save-button").textContent = manual ? "Save entry" : scanning ? "Save receipt" : "Save changes";
  $("review").hidden = false;
  showItemSum();
}

function openReceiptDialog(receipt, mode) {
  if ($("scan-button").disabled || reviewMode !== "scan") return;
  reviewMode = mode;
  current = receipt;
  $("edit-status").textContent = "";
  $("edit-heading").textContent = mode === "manual" ? "Add items manually" : "Edit saved receipt";
  const dialog = $("edit-dialog");
  dialog.append($("review"));
  showReceiptForm(receipt);
  dialog.showModal();
  if (mode === "manual") $("draft-items").querySelector(".name").focus();
  else $("purchase-date").focus();
}

$("manual-add").addEventListener("click", () => {
  const today = new Date();
  openReceiptDialog({
    manual_id: crypto.randomUUID().replaceAll("-", ""),
    source_name: "Manual entry",
    date: currentMonth() + "-" + String(today.getDate()).padStart(2, "0"),
    paid_cents: null,
    items: [],
  }, "manual");
});

$("edit-dialog").addEventListener("close", () => {
  reviewMode = "scan";
  current = null;
  $("review").hidden = true;
  $("scan").append($("review"));
});
$("edit-dialog").addEventListener("cancel", (event) => {
  if ($("save-button").disabled) event.preventDefault();
});

async function scanNext(message = "") {
  setReceiptPreview();
  current = null;
  $("review").hidden = true;
  while (queue.length) {
    const file = queue.shift();
    const progress = (batchSize - queue.length) + " of " + batchSize;
    $("scan-status").textContent = (message ? message + " " : "") + "Scanning " + progress + "…";
    const data = new FormData();
    data.append("image", file);
    try {
      current = await api("/scan", { method: "POST", body: data });
    } catch (error) {
      message = (message ? message + " " : "") + file.name + " — " + error.message;
      continue;
    }

    setReceiptPreview(file);
    showReceiptForm(current);
    $("scan-status").textContent = (message ? message + " " : "") + "Reviewing " + progress + ".";
    return;
  }
  $("scan-status").textContent = message || "All selected receipts have been processed.";
  $("upload-form").reset();
  updateFileCaption();
  setUploadBusy(false);
}

function element(tag, className, text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function receiptCard(receipt, date) {
  const card = element("article", "receipt-card");
  const header = element("div", "receipt-heading");
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.dataset.receiptId = receipt.id;
  checkbox.dataset.imageHash = receipt.image_hash;
  checkbox.setAttribute("aria-label", "Select receipt " + receipt.source_name + " from " + date);

  const icon = element("span", "icon icon-receipt");
  icon.setAttribute("aria-hidden", "true");
  const caption = element("div", "receipt-caption");
  const count = receipt.items.length;
  caption.append(element("strong", "", receipt.source_name),
    element("span", "", count + (count === 1 ? " item" : " items")));
  const edit = element("button", "secondary receipt-edit", "Edit");
  edit.type = "button";
  edit.disabled = $("scan-button").disabled;
  edit.setAttribute("aria-label", "Edit receipt " + receipt.source_name + " from " + date);
  edit.addEventListener("click", () => openReceiptDialog(receipt, "edit"));
  header.append(checkbox, icon, caption, element("strong", "receipt-amount", money(receipt.paid_cents)), edit);

  const items = element("ul", "item-list");
  for (const item of receipt.items) {
    const row = document.createElement("li");
    row.append(element("span", "", item.name), element("span", "item-amount", money(item.price_cents)));
    items.append(row);
  }
  card.append(header, items);
  return card;
}

function renderHistory(receipts) {
  const days = new Map();
  for (const receipt of receipts) {
    if (!days.has(receipt.date)) days.set(receipt.date, []);
    days.get(receipt.date).push(receipt);
  }

  const content = document.createDocumentFragment();
  for (const [date, dayReceipts] of days) {
    const section = element("section", "day-group");
    const dateLabel = dateFormat.format(new Date(date + "T00:00:00Z"));
    const heading = element("div", "day-heading");
    const total = dayReceipts.reduce((sum, receipt) => sum + receipt.paid_cents, 0);
    heading.append(element("h3", "", dateLabel), element("span", "day-total", money(total)));
    section.append(heading);
    for (const receipt of dayReceipts) section.append(receiptCard(receipt, dateLabel));
    content.append(section);
  }
  $("history").replaceChildren(content);
}
function checkedReceipts() {
  return $("history").querySelectorAll("input[type=checkbox]:checked");
}

function updateDeleteButton() {
  $("delete-selected").disabled = historyLoading || deletingReceipts || checkedReceipts().length === 0;
}

async function loadHistory() {
  const requestId = ++historyRequest;
  historyLoading = true;
  updateDeleteButton();
  $("history-status").textContent = "Loading receipts…";

  try {
    const data = await api("/receipts?" + filters);
    if (requestId !== historyRequest) return;

    $("month-label").textContent = monthFormat.format(monthDate(data.month)) + " total";
    $("month-total").textContent = money(data.month_total);
    $("current-month-comparison").hidden = monthView && data.month === viewedMonth;
    $("range-total").textContent = money(data.range_total);
    const count = data.receipts.length;
    $("receipt-count").textContent = count + (count === 1 ? " receipt" : " receipts");
    renderHistory(data.receipts);
    $("history-status").textContent = data.receipts.length ? "" : "No saved receipts in this date range.";
  } catch (error) {
    if (requestId !== historyRequest) return;
    $("range-total").textContent = "—";
    $("receipt-count").textContent = "";
    $("history").replaceChildren();
    $("history-status").textContent = error.message;
  } finally {
    if (requestId === historyRequest) {
      historyLoading = false;
      updateDeleteButton();
    }
  }
}

function updateFileCaption() {
  const files = $("images").files;
  $("file-caption").textContent = files.length === 1 ? files[0].name :
    files.length ? files.length + " images selected" : "Choose receipt images";
}

$("images").addEventListener("change", updateFileCaption);
$("upload-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("scan-button").disabled) return;
  queue.push(...$("images").files);
  batchSize = queue.length;
  setUploadBusy(true);
  scanNext();
});

$("add-item").addEventListener("click", () => addItem(null, true));
$("draft-items").addEventListener("input", showItemSum);
$("paid").addEventListener("input", showItemSum);
$("use-item-total").addEventListener("click", () => {
  $("paid").value = (itemSum() / 100).toFixed(2);
  showItemSum();
});
$("skip").addEventListener("click", () => {
  if (reviewMode !== "scan") $("edit-dialog").close();
  else scanNext("Receipt skipped.");
});

$("review").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!current || $("save-button").disabled) return;
  const items = [...$("draft-items").rows].map((row) => ({
    name: row.querySelector(".name").value.trim(),
    price_cents: asCents(row.querySelector(".price")),
  }));
  if (!items.length || items.some((item) => !item.name || item.price_cents === null)) {
    $("review-status").textContent = "Add at least one item and fill in each name and price.";
    return;
  }
  const mode = reviewMode;
  const payload = {
    ...(mode === "manual"
      ? { manual_id: current.manual_id }
      : { image_hash: current.image_hash, source_name: current.source_name }),
    date: $("purchase-date").value,
    paid_cents: asCents($("paid")),
    items,
  };

  $("save-button").disabled = true;
  $("skip").disabled = true;
  $("review-status").textContent = "Saving receipt…";
  try {
    const path = mode === "edit" ? "/receipts/" + current.id : "/receipts";
    await api(path, {
      method: mode === "edit" ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (mode !== "scan") {
      $("edit-dialog").close();
      $("edit-status").textContent = mode === "manual" ? "Manual entry saved." : "Receipt updated.";
      $("history-heading").focus({ preventScroll: true });
    } else {
      scanNext("Receipt saved.");
    }
    loadHistory();
  } catch (error) {
    $("review-status").textContent = error.message;
  } finally {
    $("save-button").disabled = false;
    $("skip").disabled = false;
  }
});

$("history").addEventListener("change", updateDeleteButton);
$("delete-selected").addEventListener("click", async () => {
  if ($("delete-selected").disabled) return;
  const receipts = Array.from(checkedReceipts(), ({ dataset }) => ({
    id: Number(dataset.receiptId),
    image_hash: dataset.imageHash,
  }));
  const label = receipts.length === 1 ? "1 receipt" : receipts.length + " receipts";
  if (!window.confirm("Permanently delete " + label + " and their items?")) return;

  deletingReceipts = true;
  updateDeleteButton();
  $("delete-status").textContent = "Deleting receipts…";
  try {
    const { deleted } = await api("/receipts", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ receipts }),
    });
    $("delete-status").textContent = deleted === 1 ? "Deleted 1 receipt." :
      deleted ? "Deleted " + deleted + " receipts." : "The selected receipts were already removed.";
    await loadHistory();
  } catch (error) {
    $("delete-status").textContent = error.message;
  } finally {
    deletingReceipts = false;
    updateDeleteButton();
  }
});

$("previous-month").addEventListener("click", () => showMonth(shiftMonth(viewedMonth, -1)));
$("next-month").addEventListener("click", () => showMonth(shiftMonth(viewedMonth, 1)));
$("current-month").addEventListener("click", () => showMonth(currentMonth()));
$("filters").addEventListener("submit", (event) => {
  event.preventDefault();
  monthView = false;
  applyFilters();
});
$("clear").addEventListener("click", () => {
  $("filters").reset();
  monthView = false;
  applyFilters();
});

showMonth(viewedMonth);

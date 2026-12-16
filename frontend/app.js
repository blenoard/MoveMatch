// MoveMatch interface. The browser calls the API directly (fetch) and builds the HTML here.
// The backend stays the authority for all business rules and access checks: this file only shows what the API
// answers. Buttons that a role may not use are hidden for convenience, but the server enforces the rules.
"use strict";

const view = document.getElementById("view");
const nav = document.getElementById("nav");
const notice = document.getElementById("notice");
const account = document.getElementById("account");

// Company names of the demo data (movematch/seed.json), used to label offers.
const COMPANIES = { 7: "Umzüge Keller GmbH", 8: "Rhein Transport AG", 9: "Zügelprofi Basel" };
// The contact is shown to the customer only after the booking, for questions and changes (rule 11).
const COMPANY_CONTACT = { 7: "dispatch@keller-umzuege.example", 8: "office@rhein-transport.example", 9: "info@zuegelprofi-basel.example" };
const STATUS_TEXT = { open: "open", offers_received: "offers received", assigned: "booked", completed: "completed",
                      pending: "pending", accepted: "accepted", declined: "declined" };
const DEMO_USERS = [["lena", "customer"], ["marc", "customer"], ["tobias", "customer"],
                    ["keller", "company"], ["rhein", "company"], ["zuegelprofi", "company"]];

// The signed-in user ({ username, role, displayName, customerId, companyId }) or null for a visitor.
// The session itself is an HttpOnly cookie that JavaScript cannot read; only the CSRF token is kept here.
let user = null;
let csrfToken = null;
let page = "home";
let furnitureTypes = [];
let keepNotice = false;  // a message shown right before a page change stays for the next page

// ----- API access ---------------------------------------------------------------------------------
// Every call returns { ok, status, data }. Error bodies always have the shape { code, message }.
async function api(method, path, body) {
  const headers = { "Content-Type": "application/json" };
  if (method !== "GET" && csrfToken) headers["X-CSRF-Token"] = csrfToken;  // proves the request comes from this page
  try {
    const response = await fetch(path, { method, headers, credentials: "same-origin",
                                         body: body ? JSON.stringify(body) : undefined });
    const data = response.status === 204 ? null : await response.json();
    // 401 on a protected call: the session has expired or was ended elsewhere -> back to the start page.
    if (response.status === 401 && user && !path.startsWith("/auth/")) {
      user = null; csrfToken = null;
      showNotice("error", "Your session has ended. Please sign in again.");
      go("home");
    }
    return { ok: response.ok, status: response.status, data };
  } catch (error) {
    return { ok: false, status: 0, data: { code: "network", message: "The server cannot be reached." } };
  }
}

// ----- small helpers --------------------------------------------------------------------------------
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function showNotice(kind, text) {
  notice.innerHTML = text ? `<p class="${kind}">${escapeHtml(text)}</p>` : "";
  keepNotice = Boolean(text);
}
// Turns an API error into a sentence for the user (field names of the API are made readable).
const FIELD_NAMES = { movingDate: "Moving date", price: "Price", items: "Furniture", distanceKm: "Distance" };
// Missing or badly formatted input: the technical message of the validation is replaced by a plain sentence.
const INPUT_HINTS = { "body.movingDate": "Please choose a moving date.",
                      "body.distanceKm": "Please enter the distance in whole kilometres (at least 1).",
                      "body.fromAddress.postalCode": "Postal code (from) must have 4 digits.",
                      "body.toAddress.postalCode": "Postal code (to) must have 4 digits.",
                      "body.fromAddress.city": "Please enter the city you are moving from.",
                      "body.toAddress.city": "Please enter the city you are moving to.",
                      "body.fromAddress.floor": "Floor (from) must be a whole number, 0 for the ground floor.",
                      "body.toAddress.floor": "Floor (to) must be a whole number, 0 for the ground floor.",
                      "body.price": "Please enter a price in whole CHF." };
function errorText(result) {
  const hint = INPUT_HINTS[result.data.message.split(":")[0]];
  if (hint) return hint;
  let message = result.data.message;
  for (const [field, label] of Object.entries(FIELD_NAMES)) {
    if (message.startsWith(field + ":")) message = label + ":" + message.slice(field.length + 1);
  }
  return message.replace(": must ", " must ");  // "Moving date must not lie in the past."
}
function formatDate(iso) {
  const [year, month, day] = iso.split("-");
  return `${day}.${month}.${year}`;
}
function chf(amount) {
  return "CHF " + Number(amount).toLocaleString("de-CH");
}
function route(request) {
  return `${escapeHtml(request.fromAddress.postalCode)} ${escapeHtml(request.fromAddress.city)} → ` +
         `${escapeHtml(request.toAddress.postalCode)} ${escapeHtml(request.toAddress.city)}`;
}
function statusBadge(status) {
  return `<span class="status ${status}">${STATUS_TEXT[status] || status}</span>`;
}
function priceRange(r) {
  return `<span class="range">${chf(r.priceMin)} – ${r.priceMax.toLocaleString("de-CH")}</span>`;
}
function furnitureName(id) {
  const found = furnitureTypes.find((f) => f.id === id);
  return found ? found.name : `Type ${id}`;
}
function companyName(id) {
  return COMPANIES[id] || `Company ${id}`;
}
// Rule 11: after the booking, customer and company settle changes and cancellations directly with each other.
function contactText(offer) {
  const email = offer && COMPANY_CONTACT[offer.companyId];
  return email ? `<p class="contact"><strong>Questions or a change of plans?</strong> Contact ${escapeHtml(companyName(offer.companyId))}
    directly: <a href="mailto:${email}">${email}</a>. For cancellations the terms of the company apply.</p>` : "";
}
function itemsText(request) {
  return request.items.filter((i) => i.quantity > 0)
    .map((i) => `${i.quantity} × ${escapeHtml(furnitureName(i.furnitureTypeId))}`).join(", ");
}
function requestSummary(request) {
  const floor = (a) => `floor ${a.floor}, ${a.hasLift ? "lift" : "no lift"}`;
  return `<p class="route">${route(request)}</p>
    <p class="muted">Moving date ${formatDate(request.movingDate)} · ${request.distanceKm} km ·
      ${request.volumeM3 ?? "?"} m³ · from ${floor(request.fromAddress)} · to ${floor(request.toAddress)}</p>
    <p class="muted">${itemsText(request)}</p>
    ${request.priceMin ? `<p>Price range ${priceRange(request)}</p>` : ""}`;
}
// The four stages of a request as a progress bar: published -> offers received -> booked -> completed.
const STAGES = ["Published", "Offers received", "Booked", "Completed"];
const STAGE_OF = { open: 0, offers_received: 1, assigned: 2, completed: 3 };
function progress(status) {
  const now = STAGE_OF[status] ?? 0;
  return `<ol class="progress" aria-label="Progress: ${STAGES[now]}">${STAGES.map((label, i) =>
    `<li class="${i < now || (i === now && now === 3) ? "done" : i === now ? "now" : ""}">${label}</li>`).join("")}</ol>`;
}
function stats(tiles) {
  return `<div class="stats">${tiles.map(([value, label, kind]) =>
    `<div class="stat ${kind || ""}"><b>${value}</b><span>${label}</span></div>`).join("")}</div>`;
}
function emptyState(text) {
  return `<div class="empty"><img src="logo.svg" alt=""><p>${text}</p></div>`;
}
// Where a price lies within the allowed range, as a marker on a bar. The position is set through the
// element's style object after rendering, because the page's Content-Security-Policy blocks inline styles.
function priceBar(price, request) {
  const span = Math.max(1, request.priceMax - request.priceMin);
  const percent = Math.min(100, Math.max(0, ((price - request.priceMin) / span) * 100));
  return `<div class="pricebar" title="Allowed range ${chf(request.priceMin)} to ${chf(request.priceMax)}">
    <span class="marker" data-pos="${percent.toFixed(1)}"></span>
    <span class="lo">${chf(request.priceMin)}</span><span class="hi">${chf(request.priceMax)}</span></div>`;
}
function placeMarkers() {
  for (const marker of view.querySelectorAll("[data-pos]")) marker.style.left = marker.dataset.pos + "%";
}

// ----- confirmation window ----------------------------------------------------------------------------
// For actions that cannot be undone. Resolves to true only if the user clicks the confirm button; the X,
// the Escape key and a click on the grey area around the window close it without doing anything.
function confirmDialog({ title, html, button, kind }) {
  return new Promise((resolve) => {
    const dialog = document.createElement("dialog");
    dialog.setAttribute("aria-labelledby", "dialog-title");
    dialog.innerHTML = `<button type="button" class="close" aria-label="Close">×</button>
      <h3 id="dialog-title">${escapeHtml(title)}</h3>${html}
      <button type="button" class="confirm ${kind}">${escapeHtml(button)}</button>`;
    dialog.onclick = (event) => {
      const box = dialog.getBoundingClientRect();
      const outside = event.target === dialog && (event.clientX < box.left || event.clientX > box.right ||
                                                  event.clientY < box.top || event.clientY > box.bottom);
      if (event.target.classList.contains("confirm")) dialog.close("yes");
      else if (outside || event.target.classList.contains("close")) dialog.close();
    };
    dialog.onclose = () => { dialog.remove(); resolve(dialog.returnValue === "yes"); };
    document.body.append(dialog);
    dialog.showModal();
  });
}
// What a customer can do with a request depends on its status (rule 8; the API enforces it):
// before the booking it is deleted, a booked move is binding, a completed move is removed from the list.
const REMOVE_TEXT = { open: "Delete", offers_received: "Delete", completed: "Remove from list" };
async function removeRequest(request, offerCount) {
  const completed = request.status === "completed";
  const confirmed = await confirmDialog({
    title: completed ? `Remove ${request.reference} from your list?` : `Delete ${request.reference}?`,
    html: `<div class="summary"><p class="route">${route(request)}</p><p class="muted">${formatDate(request.movingDate)}</p></div>
      <p>${completed ? "This move is completed. It disappears from your list; the moving company keeps its record."
        : offerCount ? `${offerCount === 1 ? "The offer" : `All ${offerCount} offers`} on this request will be deleted too. This cannot be undone.`
        : "The request is removed from the marketplace. This cannot be undone."}</p>`,
    button: completed ? "Remove from list" : "Delete request", kind: completed ? "" : "danger" });
  if (!confirmed) return;
  const result = await api("DELETE", `/moving-requests/${request.id}`);
  showNotice(result.ok ? "ok" : "error", !result.ok ? errorText(result)
    : completed ? `${request.reference} was removed from your list.` : `Request ${request.reference} was deleted.`);
  go("home");
}

// ----- sign in and sign out ---------------------------------------------------------------------------
function renderAccount() {
  account.innerHTML = user
    ? `<span class="avatar" aria-hidden="true">${escapeHtml(user.displayName[0])}</span>
       <span><strong>${escapeHtml(user.displayName)}</strong><br><span class="muted-light">${user.role === "company" ? "Moving company" : "Customer"}</span></span>
       <button type="button" id="logout">Sign out</button>`
    : "";
}
account.addEventListener("click", async (event) => {
  if (event.target.id !== "logout") return;
  await api("POST", "/auth/logout");
  user = null; csrfToken = null;
  showNotice("ok", "You are signed out.");
  go("home");
});

// ----- navigation -----------------------------------------------------------------------------------
const PAGES = {
  customer: [["home", "My requests"], ["new", "+ New request"]],
  company: [["home", "Marketplace"], ["offers", "My offers"]],
};
function renderNav() {
  nav.innerHTML = user ? PAGES[user.role].map(([key, label]) =>
    `<button class="${page === key ? "current" : ""}" data-page="${key}">${label}</button>`).join("") : "";
}
nav.addEventListener("click", (event) => {
  if (event.target.dataset.page) { showNotice(); go(event.target.dataset.page); }
});

async function go(nextPage, argument) {
  if (!keepNotice) showNotice();
  keepNotice = false;
  page = nextPage;
  renderAccount();
  renderNav();
  if (!furnitureTypes.length) {
    const result = await api("GET", "/furniture-types");  // public
    if (result.ok) furnitureTypes = result.data;
  }
  view.onclick = null;
  if (!user) await renderStartPage();
  else if (user.role === "customer") {
    if (page === "new") renderRequestForm(null);
    else if (page === "edit") renderRequestForm(argument);
    else if (page === "detail") await renderCustomerDetail(argument);
    else await renderMyRequests();
  } else if (page === "offers") await renderMyOffers();
  else if (page === "detail") await renderCompanyDetail(argument);
  else await renderMarketplace();
  placeMarkers();
  window.scrollTo(0, 0);
}

// ----- visitor: start page with login ---------------------------------------------------------------------
function renderStartPage() {
  view.innerHTML = `<section class="hero">
      <div class="hero-text">
        <h2>Describe your move once.<br><em>Compare fair offers.</em></h2>
        <p>MoveMatch calculates a price range for your move. Moving companies with free capacity send offers
           within that range, and you book the one that fits — no more filling in ten different forms.</p>
        <img src="hero.svg" alt="A moving truck between an old and a new home" width="480" height="300">
      </div>
      <form id="login-form" class="card login">
        <h2>Sign in</h2>
        <label>Username <input name="username" autocomplete="username" required></label>
        <label>Password <span class="password">
          <input name="password" type="password" autocomplete="current-password" required>
          <button type="button" id="show-password" aria-label="Show password" aria-pressed="false">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/><path class="slash" d="M4 4l16 16"/></svg>
          </button></span></label>
        <div id="login-error"></div>
        <button type="submit" class="primary">Sign in</button>
        <div class="demo">
          <strong>Try a demo account</strong> (all fictional). Click a name to sign in, or type it yourself.
          The password has this format: <code>username-demo-2026</code>, for example <code>lena-demo-2026</code>.
          <div class="chips">${DEMO_USERS.map(([name, role]) =>
            `<button type="button" data-demo="${name}">${name} · ${role}</button>`).join("")}</div>
        </div>
      </form>
    </section>
    <section class="steps">
      <div class="card"><span class="num">1</span><h3>Describe the move</h3>
        <p class="muted">Addresses, floors, lift, distance, date and the furniture you take along — in one standard form.</p></div>
      <div class="card"><span class="num">2</span><h3>Get offers in a fair range</h3>
        <p class="muted">Moving companies browse the marketplace by date and place and send one offer within the price range.</p></div>
      <div class="card"><span class="num">3</span><h3>Compare and book</h3>
        <p class="muted">See where each price lies in the range, accept the best offer, and the move is booked.</p></div>
    </section>
    <section class="card">
      <h3>How the price range is calculated</h3>
      <div class="formula"><span>CHF 350 base</span>+<span>CHF 3 per km</span>+<span>CHF 60 per m³ of furniture</span>+
        <span>CHF 50 per floor without lift</span>→<span>± 15 %, rounded to CHF 50</span></div>
      <p class="muted">Example: 90 km, 10.5 m³ and 3 floors without lift give an estimate of CHF 1,400 and the range CHF 1,200 – 1,600.</p>
    </section>`;
  const form = document.getElementById("login-form");
  document.getElementById("show-password").onclick = (event) => {
    const button = event.currentTarget;
    const show = form.password.type === "password";
    form.password.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", show);
    button.setAttribute("aria-label", show ? "Hide password" : "Show password");
  };
  view.onclick = (event) => {
    const name = event.target.dataset.demo;
    if (!name) return;
    form.username.value = name;
    form.password.value = `${name}-demo-2026`;
    form.requestSubmit();
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const result = await api("POST", "/auth/login",
                             { username: form.username.value.trim(), password: form.password.value });
    if (!result.ok) {
      document.getElementById("login-error").innerHTML = `<p class="field-error">${escapeHtml(errorText(result))}</p>`;
      return;
    }
    user = result.data.user;
    csrfToken = result.data.csrfToken;
    showNotice("ok", `Welcome, ${user.displayName}.`);
    go("home");
  };
}

// ----- customer: my requests ------------------------------------------------------------------------
async function renderMyRequests() {
  // The API returns only the requests of this customer and only the offers on them.
  const [requests, offers] = await Promise.all([api("GET", "/moving-requests"), api("GET", "/offers")]);
  if (!requests.ok) return showNotice("error", errorText(requests));
  const allOffers = offers.ok ? offers.data : [];
  const offersOf = (id) => allOffers.filter((o) => o.movingRequestId === id);
  const pending = allOffers.filter((o) => o.status === "pending").length;
  const count = (status) => requests.data.filter((r) => r.status === status).length;
  view.innerHTML = `<div class="head"><h2>My requests</h2><button class="primary" data-page-link="new">+ New request</button></div>
    ${stats([[requests.data.length, "moving requests"], [pending, "offers waiting for you", pending ? "hot" : ""],
             [count("assigned"), "moves booked", "good"], [count("completed"), "moves completed"]])}
    ${requests.data.length ? `<div class="cards">${requests.data.map((r) => {
      const list = offersOf(r.id);
      const best = list.filter((o) => o.status !== "declined").sort((a, b) => a.price - b.price)[0];
      const accepted = list.find((o) => o.status === "accepted");
      return `<div class="card">
        <div class="head"><h3>${escapeHtml(r.reference)}</h3>${statusBadge(r.status)}</div>
        ${progress(r.status)}
        <p class="route">${route(r)}</p>
        <p class="muted">${formatDate(r.movingDate)} · ${r.volumeM3} m³ · ${priceRange(r)}</p>
        <p>${accepted ? `Booked with <strong>${escapeHtml(companyName(accepted.companyId))}</strong> for ${chf(accepted.price)}`
          : list.length ? `<strong>${list.length}</strong> offer${list.length > 1 ? "s" : ""}, lowest ${chf(best.price)}`
          : `<span class="muted">No offers yet</span>`}</p>
        <div class="actions"><button data-open="${r.id}">${list.some((o) => o.status === "pending") ? "Compare offers" : "Open"}</button>
          ${REMOVE_TEXT[r.status] ? `<button class="quiet" data-remove="${r.id}" aria-label="${REMOVE_TEXT[r.status]}: ${escapeHtml(r.reference)}">${REMOVE_TEXT[r.status]}</button>` : ""}</div>
      </div>`; }).join("")}</div>`
      : emptyState(`You have no moving requests yet. Click "New request" to describe your move.`)}`;
  view.onclick = (event) => {
    if (event.target.dataset.open) go("detail", Number(event.target.dataset.open));
    if (event.target.dataset.pageLink) go(event.target.dataset.pageLink);
    if (event.target.dataset.remove) {
      const request = requests.data.find((r) => r.id === Number(event.target.dataset.remove));
      removeRequest(request, offersOf(request.id).length);
    }
  };
}

// ----- customer: create or change a request (Workflow A) ---------------------------------------------
function addressFields(prefix, title, address) {
  return `<fieldset class="card"><legend>${title}</legend><div class="row">
    <label>Postal code <input name="${prefix}PostalCode" required pattern="[0-9]{4}" maxlength="4" size="5"
      value="${escapeHtml(address?.postalCode)}"></label>
    <label>City <input name="${prefix}City" required value="${escapeHtml(address?.city)}"></label>
    <label>Floor <input name="${prefix}Floor" type="number" min="0" step="1" required value="${address?.floor ?? 0}"></label>
    <label class="check"><input name="${prefix}HasLift" type="checkbox" ${address?.hasLift ? "checked" : ""}> Lift</label>
  </div></fieldset>`;
}

function renderRequestForm(existing) {
  const quantity = (id) => existing?.items.find((i) => i.furnitureTypeId === id)?.quantity ?? 0;
  view.innerHTML = `<h2>${existing ? "Change request " + escapeHtml(existing.reference) : "New moving request"}</h2>
    <p class="muted">Step 1: describe the move. Step 2: check the price range. Step 3: publish it on the marketplace.</p>
    <form id="request-form" novalidate>
      ${addressFields("from", "Moving from", existing?.fromAddress)}
      ${addressFields("to", "Moving to", existing?.toAddress)}
      <fieldset class="card"><legend>Move</legend><div class="row">
        <label>Distance (km) <input name="distanceKm" type="number" min="1" step="1" required value="${existing?.distanceKm ?? ""}"></label>
        <label>Moving date <input name="movingDate" type="date" required value="${existing?.movingDate ?? ""}"></label>
      </div></fieldset>
      <fieldset class="card"><legend>Furniture</legend><div class="furniture">
        ${furnitureTypes.map((f) => `<div class="stepper">
          <span class="name">${escapeHtml(f.name)}</span>
          <button type="button" class="secondary" data-step="-1" data-type="${f.id}" aria-label="Less ${escapeHtml(f.name)}">−</button>
          <input type="number" id="quantity-${f.id}" min="0" step="1" inputmode="numeric" value="${quantity(f.id)}" aria-label="Number of ${escapeHtml(f.name)}">
          <button type="button" class="secondary" data-step="1" data-type="${f.id}" aria-label="More ${escapeHtml(f.name)}">+</button>
          <span class="muted">${f.volumeM3} m³ each</span></div>`).join("")}
      </div></fieldset>
      <div id="form-error"></div>
      <div id="review"></div>
      <div class="actions" id="form-actions">
        <button type="submit" class="primary">${existing ? "Calculate new price range" : "Calculate price range"}</button>
        <button type="button" class="secondary" id="cancel">Cancel</button>
      </div>
    </form>`;
  const formElement = document.getElementById("request-form");
  // The number can be typed or changed with the buttons; an empty or negative input counts as 0.
  const quantityInput = (id) => document.getElementById(`quantity-${id}`);
  const readQuantity = (id) => Math.max(0, Math.floor(Number(quantityInput(id).value) || 0));
  for (const f of furnitureTypes) {
    quantityInput(f.id).onfocus = (event) => event.target.select();
    quantityInput(f.id).onchange = (event) => { event.target.value = readQuantity(f.id); };
  }
  const readBody = () => {
    const form = new FormData(formElement);
    const address = (prefix) => ({
      postalCode: form.get(prefix + "PostalCode").trim(), city: form.get(prefix + "City").trim(),
      floor: Number(form.get(prefix + "Floor")), hasLift: form.get(prefix + "HasLift") === "on",
    });
    return {
      fromAddress: address("from"), toAddress: address("to"),
      distanceKm: Number(form.get("distanceKm")), movingDate: form.get("movingDate"),
      // only the furniture types with a quantity are sent
      items: furnitureTypes.map((f) => ({ furnitureTypeId: f.id,
        quantity: readQuantity(f.id) })).filter((i) => i.quantity > 0),
    };
  };
  const clearReview = () => { document.getElementById("review").innerHTML = ""; };
  // Any change after the review makes the shown price range outdated.
  formElement.oninput = clearReview;
  view.onclick = async (event) => {
    const { step, type } = event.target.dataset;
    if (step) {
      quantityInput(type).value = Math.max(0, readQuantity(type) + Number(step));
      clearReview();
    }
    if (event.target.id === "cancel") existing ? go("detail", existing.id) : go("home");
    if (event.target.id === "publish") {
      // Step 4 of Workflow A: only now is the request saved.
      const body = readBody();
      const result = existing ? await api("PUT", `/moving-requests/${existing.id}`, body)
                              : await api("POST", "/moving-requests", body);
      if (!result.ok) {
        clearReview();
        document.getElementById("form-error").innerHTML = `<p class="field-error">${escapeHtml(errorText(result))}</p>`;
        return;
      }
      showNotice("ok", existing ? `Request ${result.data.reference} was changed. Price range: CHF ${result.data.priceMin} – ${result.data.priceMax}.`
        : `Request ${result.data.reference} is published. Price range: CHF ${result.data.priceMin} – ${result.data.priceMax}.`);
      go("detail", result.data.id);
    }
  };
  // Steps 2 and 3 of Workflow A: the API checks the input and calculates the range; nothing is saved yet.
  formElement.onsubmit = async (event) => {
    event.preventDefault();
    document.getElementById("form-error").innerHTML = "";
    const body = readBody();
    if (!body.items.length) body.items = [{ furnitureTypeId: furnitureTypes[0]?.id ?? 1, quantity: 0 }];  // API explains the rule
    const result = await api("POST", "/price-estimates", body);
    if (!result.ok) {
      // The input stays in the form; the message of the API is shown below the form.
      clearReview();
      document.getElementById("form-error").innerHTML = `<p class="field-error">${escapeHtml(errorText(result))}</p>`;
      return;
    }
    document.getElementById("review").innerHTML = `<div class="card review">
      <h3>Review before ${existing ? "saving" : "publishing"}</h3>
      ${requestSummary({ ...body, ...result.data })}
      <p class="muted">Companies can offer prices within this range. Nothing is saved yet.</p>
      <div class="actions"><button type="button" class="primary" id="publish">${existing ? "Save changes" : "Publish request"}</button></div>
    </div>`;
    document.getElementById("publish").focus();
  };
}

// ----- customer: request detail with offers (Workflow A, step 5) --------------------------------------
async function renderCustomerDetail(requestId) {
  const [request, offers] = await Promise.all([
    api("GET", `/moving-requests/${requestId}`), api("GET", `/offers?movingRequestId=${requestId}`)]);
  if (!request.ok) { showNotice("error", errorText(request)); return go("home"); }
  const r = request.data;
  const list = (offers.ok ? offers.data : []).slice().sort((a, b) => a.price - b.price);
  const lowest = list.find((o) => o.status === "pending");
  const canChange = r.status === "open";
  const canDelete = r.status === "open" || r.status === "offers_received";
  view.innerHTML = `<div class="head"><h2>Request ${escapeHtml(r.reference)}</h2>${statusBadge(r.status)}</div>
    <div class="card">${progress(r.status)}${requestSummary(r)}
      <div class="actions">
        ${canChange ? `<button class="secondary" id="edit">Change request</button>` : ""}
        <button class="secondary" id="back">Back to my requests</button>
        ${REMOVE_TEXT[r.status] ? `<button class="quiet" id="remove">${canDelete ? "Delete request" : "Remove from list"}</button>` : ""}
      </div>
      ${r.status === "offers_received" ? `<p class="muted">A request can only be changed while it has no offers.</p>` : ""}
      ${r.status === "assigned" ? `<p class="muted">This booking is binding, so the request cannot be changed or deleted.</p>
        ${contactText(list.find((o) => o.status === "accepted"))}` : ""}
    </div>
    <h3>Offers (${list.length})</h3>
    ${list.length ? list.map((o) => `<div class="card offer ${o === lowest && list.filter((x) => x.status === "pending").length > 1 ? "best" : ""}">
      <div>
        <div class="head"><h3>${escapeHtml(companyName(o.companyId))}</h3>
          <span>${o === lowest && list.filter((x) => x.status === "pending").length > 1 ? `<span class="tag">Lowest price</span> ` : ""}${statusBadge(o.status)}</span></div>
        <p class="muted">${escapeHtml(o.message || "No message")}</p>
      </div>
      <div class="price">${chf(o.price)}</div>
      ${priceBar(o.price, r)}
      ${o.status === "pending" && canDelete ? `<div class="actions"><button class="primary" data-accept="${o.id}">Accept this offer</button></div>` : ""}
    </div>`).join("") : emptyState("No offers yet. Moving companies see your request on the marketplace.")}`;
  view.onclick = async (event) => {
    const target = event.target;
    if (target.id === "edit") return go("edit", r);
    if (target.id === "back") return go("home");
    if (target.id === "remove") return removeRequest(r, list.length);
    if (target.dataset.accept) {
      const offer = list.find((o) => o.id === Number(target.dataset.accept));
      const others = list.filter((o) => o.status === "pending").length - 1;
      const confirmed = await confirmDialog({
        title: "Book this move?",
        html: `<div class="summary"><p><strong>${escapeHtml(companyName(offer.companyId))}</strong></p>
            <p class="total">${chf(offer.price)}</p>
            <p class="muted">${route(r)} · ${formatDate(r.movingDate)}</p></div>
          <p><strong>This booking is binding</strong> and cannot be undone.${others > 0
            ? ` The other ${others === 1 ? "offer" : `${others} offers`} will be declined automatically.` : ""}</p>
          <p class="muted">If your plans change later, contact the company directly. Its own terms apply, and cancelling may cost money.</p>`,
        button: "Book now (binding)", kind: "primary" });
      if (!confirmed) return;
      const result = await api("POST", `/offers/${offer.id}/accept`);
      showNotice(result.ok ? "ok" : "error", result.ok
        ? `Offer accepted. Your move is booked with ${companyName(result.data.companyId)} for ${chf(result.data.price)}.` : errorText(result));
      go("detail", r.id);  // also after an error: refreshes the list of offers
    }
  };
}

// ----- company: marketplace (Workflow B, steps 1 to 3) --------------------------------------------------
async function renderMarketplace(filters = { dateFrom: "", dateTo: "", place: "" }) {
  // The filters are applied by the API (query parameters); empty values are left out.
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value.trim()));
  const [result, offers] = await Promise.all([
    api("GET", `/moving-requests${query.toString() ? "?" + query : ""}`), api("GET", "/offers")]);
  if (!result.ok) return showNotice("error", errorText(result));
  const own = offers.ok ? offers.data : [];  // the API returns only the offers of this company
  const offered = new Set(own.map((o) => o.movingRequestId));
  const rows = result.data;
  const filtered = Object.values(filters).some((v) => v.trim());
  view.innerHTML = `<h2>Marketplace</h2>
    ${stats([[rows.length, filtered ? "requests match the filter" : "open requests"],
             [rows.filter((r) => !offered.has(r.id)).length, "without an offer from you", "hot"],
             [own.filter((o) => o.status === "pending").length, "of your offers pending"],
             [own.filter((o) => o.status === "accepted").length, "jobs won", "good"]])}
    <form id="filters" class="card row">
      <label>Date from <input type="date" name="dateFrom" value="${escapeHtml(filters.dateFrom)}"></label>
      <label>Date to <input type="date" name="dateTo" value="${escapeHtml(filters.dateTo)}"></label>
      <label>City or postal code <input name="place" maxlength="50" placeholder="e.g. Zürich or 40" value="${escapeHtml(filters.place)}"></label>
      <button type="submit">Filter</button>
      ${filtered ? `<button type="button" class="secondary" id="reset">Reset</button>` : ""}
    </form>
    ${rows.length ? `<div class="table-wrap stack"><table><thead><tr><th>Reference</th><th>Date</th><th>Route</th><th>Volume</th><th>Price range</th><th>Status</th><th></th></tr></thead>
      <tbody>${rows.map((r) => `<tr><td class="nowrap" data-l="Reference"><strong>${escapeHtml(r.reference)}</strong></td>
        <td class="nowrap" data-l="Date">${formatDate(r.movingDate)}</td><td data-l="Route">${route(r)}</td>
        <td class="num" data-l="Volume">${r.volumeM3} m³</td><td data-l="Price range">${priceRange(r)}</td>
        <td data-l="Status">${offered.has(r.id) ? `<span class="tag mine">your offer sent</span>` : statusBadge(r.status)}</td>
        <td><button data-open="${r.id}" class="${offered.has(r.id) ? "secondary" : ""}">${offered.has(r.id) ? "View" : "Make offer"}</button></td></tr>`).join("")}</tbody></table></div>`
      : emptyState("No open requests match the filter.")}`;
  document.getElementById("filters").onsubmit = async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    await renderMarketplace({ dateFrom: form.get("dateFrom"), dateTo: form.get("dateTo"), place: form.get("place") });
  };
  view.onclick = (event) => {
    if (event.target.dataset.open) go("detail", Number(event.target.dataset.open));
    if (event.target.id === "reset") renderMarketplace();
  };
}

// ----- company: request detail with the offer form (Workflow B, steps 3 to 5) ---------------------------
async function renderCompanyDetail(requestId) {
  const [request, offers] = await Promise.all([
    api("GET", `/moving-requests/${requestId}`), api("GET", `/offers?movingRequestId=${requestId}`)]);
  if (!request.ok) { showNotice("error", errorText(request)); return go("home"); }
  const r = request.data;
  const own = (offers.ok ? offers.data : [])[0];  // the API returns only the offer of this company
  const acceptsOffers = r.status === "open" || r.status === "offers_received";
  view.innerHTML = `<div class="head"><h2>Request ${escapeHtml(r.reference)}</h2>${statusBadge(r.status)}</div>
    <div class="card">${progress(r.status)}${requestSummary(r)}</div>
    ${own ? `<div class="card offer"><div><div class="head"><h3>Your offer</h3>${statusBadge(own.status)}</div>
        <p class="muted">${escapeHtml(own.message || "No message")}</p></div>
        <div class="price">${chf(own.price)}</div>${priceBar(own.price, r)}
        <p class="muted">Offers cannot be edited. Withdraw a pending offer under "My offers" to submit a new one.</p></div>`
      : acceptsOffers ? `<form id="offer-form" class="card" novalidate>
        <h3>Submit an offer</h3>
        <div class="field"><label for="price">Price in CHF (allowed: ${r.priceMin} to ${r.priceMax})</label>
          <input id="price" name="price" type="number" step="10" min="${r.priceMin}" max="${r.priceMax}" required></div>
        <div id="price-error"></div>
        <div class="field"><label for="message">Message to the customer (optional)</label>
          <textarea id="message" name="message" maxlength="500" placeholder="e.g. team size, truck, arrival time"></textarea></div>
        <div class="actions"><button type="submit" class="primary">Submit offer</button>
          <button type="button" class="secondary" id="back">Back to the marketplace</button></div>
      </form>` : `<p class="muted">This request no longer accepts offers.</p>`}`;
  view.onclick = (event) => { if (event.target.id === "back") go("home"); };
  const form = document.getElementById("offer-form");
  if (!form) return;
  form.onsubmit = async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const body = { movingRequestId: r.id, price: Number(data.get("price")) };
    if (data.get("message").trim()) body.message = data.get("message").trim();
    const result = await api("POST", "/offers", body);
    if (!result.ok) {
      // The entered price and message stay in the form; the reason is shown at the price field.
      document.getElementById("price-error").innerHTML = `<p class="field-error">${escapeHtml(errorText(result))}</p>`;
      return;
    }
    showNotice("ok", `Offer of CHF ${result.data.price} for ${r.reference} is saved (status ${result.data.status}).`);
    go("offers");
  };
}

// ----- company: my offers (Workflow B, step 6) -----------------------------------------------------------
async function renderMyOffers() {
  const offers = await api("GET", "/offers");  // the API returns only the offers of this company
  if (!offers.ok) return showNotice("error", errorText(offers));
  const requestIds = [...new Set(offers.data.map((o) => o.movingRequestId))];
  const requests = await Promise.all(requestIds.map((id) => api("GET", `/moving-requests/${id}`)));
  const byId = Object.fromEntries(requests.filter((r) => r.ok).map((r) => [r.data.id, r.data]));
  const rows = offers.data.filter((o) => byId[o.movingRequestId]).map((o) => ({ request: byId[o.movingRequestId], offer: o }))
    .sort((a, b) => a.request.movingDate.localeCompare(b.request.movingDate));
  const won = offers.data.filter((o) => o.status === "accepted");
  view.innerHTML = `<h2>My offers</h2>
    ${stats([[offers.data.length, "offers in total"], [offers.data.filter((o) => o.status === "pending").length, "waiting for the customer", "hot"],
             [won.length, "jobs won", "good"], [chf(won.reduce((sum, o) => sum + o.price, 0)), "value of jobs won"]])}
    ${rows.length ? `<div class="table-wrap stack"><table><thead><tr><th>Request</th><th>Date</th><th>Route</th>
      <th>Our price</th><th>Offer</th><th>Request</th><th></th></tr></thead><tbody>
      ${rows.map(({ request: r, offer: o }) => `<tr><td class="nowrap" data-l="Request"><strong>${escapeHtml(r.reference)}</strong></td>
        <td class="nowrap" data-l="Date">${formatDate(r.movingDate)}</td><td data-l="Route">${route(r)}</td>
        <td class="num" data-l="Our price">${chf(o.price)}</td><td data-l="Offer">${statusBadge(o.status)}</td>
        <td data-l="Request status">${statusBadge(r.status)}</td>
        <td>${o.status === "pending" ? `<button class="danger" data-withdraw="${o.id}">Withdraw</button>` : ""}</td></tr>`).join("")}
      </tbody></table></div>` : emptyState("Your company has no offers yet. Open the marketplace to make one.")}`;
  view.onclick = async (event) => {
    const target = event.target;
    if (!target.dataset.withdraw) return;
    const { request: r, offer: o } = rows.find((row) => row.offer.id === Number(target.dataset.withdraw));
    const confirmed = await confirmDialog({
      title: "Withdraw this offer?",
      html: `<div class="summary"><p class="total">${chf(o.price)}</p><p class="muted">${escapeHtml(r.reference)} · ${route(r)} · ${formatDate(r.movingDate)}</p></div>
        <p>The customer no longer sees this offer. While the request is open you can submit a new one.</p>`,
      button: "Withdraw offer", kind: "danger" });
    if (!confirmed) return;
    const result = await api("DELETE", `/offers/${target.dataset.withdraw}`);
    showNotice(result.ok ? "ok" : "error", result.ok ? "The offer was withdrawn." : errorText(result));
    renderMyOffers();
  };
}

// ----- start: restore an existing session (page reload), otherwise show the start page ----------------------
(async () => {
  const me = await api("GET", "/auth/me");
  if (me.ok) { user = me.data.user; csrfToken = me.data.csrfToken; }
  go("home");
})();

import {ApiError, cancellationState, combineHistory, request} from "./state.mjs";

const $ = id => document.getElementById(id);
const state = {token: null, thread: null, conversations: [], entries: [], pending: null, busy: false, after: null};
let expiryTimer, retryTimer, epoch = 0;
let selectedPreview, retryAction;
const path = id => "/conversations/" + encodeURIComponent(id);
const words = value => String(value ?? "").replaceAll("_", " ").replace(/^[a-z]/, first => first.toUpperCase());
const stamp = value => value ? new Date(value).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";
const money = (value, currency) => {
  if (value == null) return "Unavailable";
  try { return new Intl.NumberFormat(undefined, {style: "currency", currency}).format(value / 100); }
  catch { return value + " minor units"; }
};
function node(tag, value, className) {
  const item = document.createElement(tag);
  if (value != null) item.textContent = value;
  if (className) item.className = className;
  return item;
}

function configureControls() {
  $("send").disabled = state.busy || Boolean(state.pending) || !$("message").value.trim();
  $("message").disabled = state.busy || Boolean(state.pending);
  $("composer-hint").textContent = !state.token ? "Sign in to send a message" :
    state.pending ? "Resolve the pending message before sending another" : "Fictional support workspace";
  $("new-chat").disabled = state.busy;
  $("chat-nav").disabled = state.busy;
  $("history-more").disabled = state.busy;
  $("sign-out").hidden = !state.token;
  $("details").hidden = !state.token;
  $("account").hidden = Boolean(state.token);
  const indicator = $("session-indicator");
  indicator.classList.toggle("signed-in", Boolean(state.token));
  indicator.querySelector("span").textContent = state.token ? "Signed in" : "Signed out";
  for (const button of $("history").querySelectorAll("button")) button.disabled = state.busy;
  for (const button of document.querySelectorAll("[data-confirm]")) {
    button.disabled = state.busy || Date.parse(button.dataset.expires) <= Date.now();
  }
}

function notice(text = "", {error = false, action, at = 0} = {}) {
  clearTimeout(retryTimer);
  retryAction = action;
  $("notice").hidden = !text;
  $("notice").classList.toggle("error", error);
  $("notice-text").textContent = text;
  $("retry").hidden = !action;
  function tick() {
    const seconds = Math.ceil((at - Date.now()) / 1000);
    $("retry").disabled = seconds > 0;
    $("retry").textContent = seconds > 0 ? "Retry in " + seconds + "s" : "Retry";
    if (seconds > 0) retryTimer = setTimeout(tick, 350);
  }
  if (action) tick();
}

function reset(text = "") {
  epoch++;
  clearTimeout(expiryTimer);
  if ($("confirmation").open) $("confirmation").close();
  selectedPreview = undefined;
  Object.assign(state, {token: null, thread: null, conversations: [], entries: [], pending: null, busy: false, after: null});
  $("message").value = "";
  $("password").value = "";
  $("login-name").value = "";
  $("login-error").hidden = true;
  notice(text, {error: Boolean(text)});
  render();
}

async function api(endpoint, options = {}) {
  const token = state.token;
  try { return await request(endpoint, {token, ...options}); }
  catch (error) {
    if (error.status === 401 && token && token === state.token) {
      reset("Your session ended. Sign in to continue.");
      $("login-name").focus();
    }
    throw error;
  }
}

function errorMessage(error) {
  const messages = {
    chat_turn_pending: "This conversation has a pending message. Retry it before sending another.",
    chat_lease_expired: "This reply timed out. Retry the same message.",
    policy_worker_unavailable: "Policy search is temporarily unavailable. You can retry this message.",
    llm_timeout: "The support service timed out. You can retry this message.",
    llm_rate_limited: "The support service reached its request limit. Please wait before retrying.",
    confirmation_expired: "This preview has expired. Ask for a new cancellation preview.",
    order_changed: "The order changed after this preview. Ask for a new preview.",
    payment_effect_changed: "The payment adjustment changed. Ask for a new preview.",
    cancellation_not_found: "This preview is no longer available in this conversation.",
  };
  if (messages[error.message]) return messages[error.message];
  if (error.status === 403) return "This workspace requires a customer account.";
  if (error.status === 404) return "This item is no longer available.";
  if (error.status === 429) return "Too many requests. Please wait before retrying.";
  if (error.status === 422) return "Check the information you entered and try again.";
  return "We couldn’t complete your request. Check your connection and try again.";
}

async function operate(callback, recover = () => undefined) {
  if (state.busy) return;
  const current = epoch;
  state.busy = true;
  configureControls();
  try { await callback(() => epoch === current); }
  catch (error) {
    if (epoch === current) await recover(error, () => epoch === current);
  } finally {
    if (epoch === current) {
      state.busy = false;
      configureControls();
    }
  }
}

async function listConversations(more = false, valid = () => true) {
  const query = new URLSearchParams({limit: "30"});
  if (more && state.after) query.set("after", state.after);
  const rows = await api("/conversations?" + query);
  if (!valid()) return;
  const known = more ? state.conversations : [];
  state.conversations = [...new Map([...known, ...rows].map(row => [row.id, row])).values()];
  state.after = rows.length === 30 ? rows.at(-1).id : null;
  renderHistory();
}

async function pages(endpoint, field, valid) {
  const rows = [];
  let cursor = 0;
  do {
    const page = await api(endpoint + "?limit=100&after=" + cursor);
    rows.push(...page[field]);
    cursor = page.next_cursor;
  } while (cursor !== null && valid());
  return rows;
}

async function loadThread(thread, valid) {
  const [messages, turns] = await Promise.all([
    pages(path(thread.id) + "/messages", "messages", valid),
    pages(path(thread.id) + "/turns", "turns", valid),
  ]);
  if (!valid()) return;
  state.thread = thread;
  state.entries = combineHistory(messages, turns);
  const saved = state.entries.find(item => item.turn)?.turn;
  state.pending = saved ? {
    id: saved.request_id, text: state.entries.find(item => item.turn === saved).message.text,
  } : null;
  render();
  $("thread").scrollTop = $("thread").scrollHeight;
}

function renderHistory() {
  const history = $("history");
  history.replaceChildren();
  const sorted = state.conversations.toSorted((a, b) => b.created_at.localeCompare(a.created_at));
  for (const conversation of sorted) {
    const entry = node("li");
    const button = node("button", stamp(conversation.created_at));
    button.type = "button";
    if (state.thread?.id === conversation.id) button.setAttribute("aria-current", "true");
    button.addEventListener("click", () => openThread(conversation));
    entry.append(button);
    history.append(entry);
  }
  $("history-placeholder").hidden = Boolean(sorted.length);
  $("history-placeholder").textContent = state.token ? "Your saved conversations appear here." : "Sign in to view your conversations.";
  $("history-more").hidden = !state.token || !state.after;
}

function card(parent, title, status, values) {
  const section = node("section", null, "data-card");
  const header = node("header");
  header.append(node("h3", title));
  if (status) header.append(node("span", words(status), "pill"));
  section.append(header);
  const list = node("dl");
  for (const [key, value] of values) {
    if (value == null || value === "") continue;
    const row = node("div");
    row.append(node("dt", key), node("dd", value));
    list.append(row);
  }
  if (list.childElementCount) section.append(list);
  parent.append(section);
  return section;
}

function cards(parent, answer) {
  const titles = [];
  const tracking = answer.tracking;
  if (tracking) {
    const section = card(parent, "Order tracking", tracking.status, [
      ["Order", tracking.order_ref], ["Last update", stamp(tracking.last_recorded_at)],
    ]);
    const trackingList = node("ul");
    for (const shipment of tracking.shipments) {
      trackingList.append(node("li", shipment.tracking_ref + " · " + words(shipment.status)));
      for (const event of shipment.events) trackingList.append(node("li", words(event.status) + " · " + stamp(event.occurred_at)));
    }
    if (trackingList.childElementCount) section.append(trackingList);
    titles.push("Order tracking");
  }
  const payment = answer.payment;
  if (payment) {
    card(parent, "Payment status", payment.status, [
      ["Order", payment.order_ref],
      ["Amount", payment.latest_payment ? money(payment.latest_payment.amount_minor, payment.latest_payment.currency) : null],
      ["Recorded", stamp(payment.latest_payment?.recorded_at)],
    ]);
    titles.push("Payment status");
  }
  const eligibility = answer.eligibility;
  if (eligibility) {
    card(parent, "Refund eligibility", eligibility.status, [
      ["Reason", words(eligibility.reason)], ["Policy", eligibility.policy_version],
      ["Estimated refund", eligibility.estimated_refund_minor == null ? null : money(eligibility.estimated_refund_minor, eligibility.currency)],
      ["Review ticket", eligibility.ticket_id],
    ]);
    titles.push("Refund eligibility");
  }
  if (answer.policy?.evidence?.length) {
    const section = card(parent, "Policy sources", null, [["Effective date", answer.policy.as_of]]);
    const group = node("div", null, "sources");
    for (const evidence of answer.policy.evidence) {
      const detail = node("details");
      const citation = evidence.citation;
      detail.append(node("summary", citation.section_title), node("p", evidence.excerpt),
        node("small", citation.title + " · " + citation.version + " · " + citation.source));
      group.append(detail);
    }
    section.append(group);
    titles.push("Policy sources");
  }
  const preview = answer.cancellation_preview;
  if (preview) {
    const status = cancellationState(preview);
    const section = card(parent, "Cancellation", {ready: "Awaiting confirmation", applied: "Applied", expired: "Expired"}[status], [
      ["Order", preview.order_ref], ["Payment effect", words(preview.effect)],
      ["Adjustment", money(preview.amount_minor, preview.currency)],
      [status === "applied" ? "Applied" : "Expires", stamp(preview.applied_at || preview.expires_at)],
    ]);
    if (status === "ready") {
      const button = node("button", "Review and confirm", "outline-button card-action");
      button.type = "button";
      button.dataset.confirm = preview.id;
      button.dataset.expires = preview.expires_at;
      button.addEventListener("click", () => openConfirmation(preview));
      section.append(button);
    }
    if (status === "expired") section.append(node("p", "Ask for a new preview to continue.", "card-note"));
    titles.push("Cancellation");
  }
  return titles;
}

function render() {
  renderHistory();
  $("welcome").hidden = Boolean(state.thread);
  $("conversation").hidden = !state.thread;
  $("conversation-date").textContent = stamp(state.thread?.created_at);
  const thread = $("thread"), detail = $("detail-cards");
  thread.replaceChildren();
  detail.replaceChildren();
  for (const [index, entry] of state.entries.entries()) {
    const role = entry.message?.author || "assistant";
    const block = node("article", null, "message " + (role === "customer" ? "customer" : "assistant"));
    block.id = "message-" + index;
    block.append(node("span", role === "customer" ? "You" : role === "staff" ? "Support staff" : "Relay", "message-meta"));
    if (entry.message) block.append(node("p", entry.message.text, "message-text"));
    else if (entry.answer) block.append(node("p", entry.answer.message, "message-text"));
    if (entry.turn) block.append(node("span", "Pending", "pill"));
    if (entry.answer) {
      const titles = cards(block, entry.answer);
      if (titles.length) {
        const summary = card(node("div"), "Latest details", null, []);
        const list = node("ul");
        for (const title of titles) {
          const li = node("li");
          const link = node("a", title);
          link.href = "#" + block.id;
          li.append(link);
          list.append(li);
        }
        summary.append(list);
        detail.replaceChildren(summary);
      }
    }
    thread.append(block);
  }
  if (state.thread && !state.entries.length) {
    thread.append(node("p", "Send a message to start this conversation.", "message-text"));
  }
  $("details-empty").hidden = Boolean(detail.childElementCount);
  configureControls();
}

function closeMenu() {
  $("sidebar").classList.remove("open");
  $("toggle-menu").setAttribute("aria-expanded", "false");
}

function askForLogin() {
  notice("Sign in to continue.");
  $("login-name").focus();
}

function openThread(thread) {
  closeMenu();
  operate(async valid => {
    notice("Loading conversation…");
    await loadThread(thread, valid);
    if (!valid()) return;
    if (state.pending) notice("This conversation has a pending message.", {action: retryPending});
    else notice();
  }, error => notice(errorMessage(error), {error: true, action: () => openThread(thread)}));
}

async function getNewConversation(valid) {
  const thread = await api("/conversations", {method: "POST"});
  if (!valid()) return null;
  state.conversations.push(thread);
  state.thread = thread;
  state.entries = [];
  state.pending = null;
  render();
  return thread;
}

function newConversation() {
  closeMenu();
  if (!state.token) return askForLogin();
  operate(async valid => {
    notice("Creating conversation…");
    await getNewConversation(valid);
    if (valid()) { notice(); $("message").focus(); }
  }, error => notice(errorMessage(error), {error: true, action: newConversation}));
}

function sendTurn(text, existing = null) {
  if (!state.token) return askForLogin();
  let current = existing;
  operate(async valid => {
    const thread = state.thread || await getNewConversation(valid);
    if (!thread || !valid()) return;
    current ||= {id: crypto.randomUUID(), text};
    state.pending = current;
    $("message").value = current.text;
    notice("Relay is working on your message…");
    const result = await api(path(thread.id) + "/turns", {method: "POST", body: {request_id: current.id, text: current.text}});
    if (!valid()) return;
    if (result.status !== "completed") throw new Error("pending");
    // Clear the retry marker only after the API has returned a completed turn.
    state.pending = null;
    $("message").value = "";
    try {
      await loadThread(thread, valid);
      if (valid()) {
        notice();
        $("thread").lastElementChild?.scrollIntoView({block: "nearest"});
      }
    } catch (error) {
      if (!valid()) return;
      notice(errorMessage(error), {error: true, action: () => openThread(thread)});
    }
  }, async (error, valid) => {
    const thread = state.thread;
    if (thread && current && error instanceof ApiError) {
      try {
        await loadThread(thread, valid);
        // Invalid requests that did not reserve a turn can be corrected.
        if (valid() && !state.pending && (error.status >= 500 || error.status === 429)) state.pending = current;
      } catch {
        if (valid()) state.pending = current;
      }
    }
    if (!valid()) return;
    notice(errorMessage(error), {
      error: true, action: state.pending ? retryPending : (!thread && !current ? () => sendTurn(text) : undefined),
      at: error.retryAt,
    });
  });
}

function retryPending() {
  if (state.pending) sendTurn(state.pending.text, state.pending);
}

function openConfirmation(preview) {
  if (state.busy || !state.token || !state.thread || cancellationState(preview) !== "ready") return;
  selectedPreview = {preview, thread: state.thread};
  $("confirm-summary").textContent = "Order " + preview.order_ref + " · " + words(preview.effect) +
    " · " + money(preview.amount_minor, preview.currency) + ". Preview expires " + stamp(preview.expires_at) + ".";
  $("confirmation").returnValue = "";
  $("confirmation").showModal();
}

function confirmSelection(selection) {
  if (!selection || !state.token || selection.thread.id !== state.thread?.id) return;
  const {preview, thread} = selection;
  if (cancellationState(preview) !== "ready") {
    notice("This preview has expired. Ask for a new cancellation preview.", {error: true});
    render();
    return;
  }
  operate(async valid => {
    notice("Submitting explicit confirmation…");
    const result = await api(path(thread.id) + "/orders/" + encodeURIComponent(preview.order_ref) +
      "/cancellations/" + encodeURIComponent(preview.id) + "/confirm", {method: "POST", body: {confirmed: true}});
    if (!valid()) return;
    if (!result.applied_at) throw new Error("invalid_confirmation_response");
    preview.applied_at = result.applied_at;
    render();
    notice("Cancellation confirmed for " + preview.order_ref + ".");
  }, error => notice(errorMessage(error), {
    error: true, action: !error.status || error.status >= 500 || error.status === 429
      ? () => openConfirmation(preview) : undefined, at: error.retryAt,
  }));
}

$("login").addEventListener("submit", event => {
  event.preventDefault();
  $("login-error").hidden = true;
  $("login-submit").disabled = true;
  $("login-submit").textContent = "Signing in…";
  operate(async valid => {
    try {
      const value = await request("/auth/token", {
        method: "POST", body: {login: $("login-name").value, password: $("password").value},
      });
      if (!valid()) return;
      state.token = value.access_token;
      await listConversations(false, valid);
      if (!valid()) return;
      expiryTimer = setTimeout(() => reset("Your session expired. Sign in to continue."), value.expires_in * 1000);
      notice();
      render();
      $("message").focus();
    } catch (error) {
      if (!valid()) return;
      if (state.token) {
        const token = state.token;
        state.token = null;
        await request("/auth/session", {method: "DELETE", token}).catch(() => {});
      }
      throw error;
    } finally {
      $("password").value = "";
      $("login-submit").disabled = false;
      $("login-submit").textContent = "Sign in";
    }
  }, error => {
    $("login-error").hidden = false;
    $("login-error").textContent = error.status === 401 ? "Check your email address and password." : errorMessage(error);
    render();
  });
});
$("sign-out").addEventListener("click", async () => {
  const token = state.token;
  reset();
  $("login-name").focus();
  try { await request("/auth/session", {method: "DELETE", token}); }
  catch { if (!state.token) notice("Signed out on this page. The server could not confirm session revocation.", {error: true}); }
});
$("composer").addEventListener("submit", event => {
  event.preventDefault();
  const text = $("message").value.trim();
  if (text && !state.pending) sendTurn(text);
});
$("message").addEventListener("input", configureControls);
$("new-chat").addEventListener("click", newConversation);
$("chat-nav").addEventListener("click", () => {
  closeMenu();
  state.thread = null;
  state.entries = [];
  state.pending = null;
  $("message").value = "";
  notice();
  render();
});
$("history-more").addEventListener("click", () => operate(
  valid => listConversations(true, valid),
  error => notice(errorMessage(error), {error: true, action: () => $("history-more").click()}),
));
$("retry").addEventListener("click", () => retryAction?.());
$("confirmation").addEventListener("close", () => {
  const selection = selectedPreview;
  selectedPreview = undefined;
  if ($("confirmation").returnValue === "confirm") confirmSelection(selection);
});
$("toggle-menu").addEventListener("click", () => {
  const open = $("sidebar").classList.toggle("open");
  $("toggle-menu").setAttribute("aria-expanded", String(open));
});
for (const button of document.querySelectorAll("[data-prompt]")) {
  button.addEventListener("click", () => {
    $("message").value = button.dataset.prompt;
    configureControls();
    if (state.token) $("message").focus();
    else askForLogin();
  });
}

render();

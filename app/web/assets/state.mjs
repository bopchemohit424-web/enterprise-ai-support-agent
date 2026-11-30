export class ApiError extends Error {
  constructor(status, detail, retryAfter) {
    super(typeof detail === "string" ? detail : detail?.code || "request_failed");
    this.status = status;
    this.detail = detail;
    this.retryAt = retryAfter;
  }
}

export function retryTime(header, now = Date.now()) {
  if (!header) return 0;
  const seconds = /^\d+(?:\.\d+)?$/.test(header) ? Number(header) : null;
  const at = seconds === null ? Date.parse(header) : now + seconds * 1000;
  return Number.isFinite(at) && at > now ? at : 0;
}

export async function request(path, {method = "GET", body, token, fetcher = globalThis.fetch} = {}) {
  const headers = {Accept: "application/json"};
  if (token) headers.Authorization = "Bearer " + token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const reply = await fetcher("/api/v1" + path, {
    method, headers, cache: "no-store", credentials: "omit",
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(45000),
  });
  if (reply.status === 204) return null;
  const data = await reply.json().catch(() => null);
  if (!reply.ok) throw new ApiError(reply.status, data?.detail, retryTime(reply.headers.get("Retry-After")));
  if (data === null) throw new Error("invalid_api_response");
  return data;
}

export function combineHistory(messages, turns) {
  const entries = new Map(turns.map(row => [row.message_id, row.turn]));
  const items = [];
  let pendingReply;
  for (const message of messages) {
    const turn = entries.get(message.id);
    if (message.author === "customer" && turn) {
      if (pendingReply) items.push(pendingReply);
      pendingReply = turn.answer ? {answer: turn.answer, unmatched: true} : undefined;
      items.push({message, turn: turn.status === "pending" ? turn : undefined});
    } else if (pendingReply && message.author === "assistant" && pendingReply.answer.message === message.text) {
      items.push({message, answer: pendingReply.answer});
      pendingReply = undefined;
    } else {
      items.push({message});
    }
  }
  if (pendingReply) items.push(pendingReply);
  return items;
}

export function cancellationState(preview, now = Date.now()) {
  if (preview.applied_at) return "applied";
  const expiration = Date.parse(preview.expires_at);
  return Number.isFinite(expiration) && expiration > now ? "ready" : "expired";
}

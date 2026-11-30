import assert from "node:assert/strict";
import test from "node:test";
import {ApiError, cancellationState, combineHistory, request, retryTime} from "../app/web/assets/state.mjs";

test("history associates persisted answers with their cards and exposes pending turns", () => {
  const messages = [
    {id: 1, author: "customer", text: "track"},
    {id: 2, author: "assistant", text: "delivered"},
    {id: 3, author: "customer", text: "payment?"},
  ];
  const answer = {message: "delivered", tracking: {status: "delivered"}};
  const pending = {request_id: "test-id", status: "pending"};
  const turns = [{message_id: 1, turn: {status: "completed", answer}}, {message_id: 3, turn: pending}];
  const entries = combineHistory(messages, turns);
  assert.equal(entries[1].answer, answer);
  assert.equal(entries[2].turn, pending);
  assert.equal(combineHistory([messages[0]], turns)[1].answer, answer);
});

test("cancellation cards distinguish active, expired, and applied previews", () => {
  const preview = {expires_at: "2026-12-01T00:00:00Z"};
  assert.equal(cancellationState(preview, Date.parse("2026-11-30T23:59:59Z")), "ready");
  assert.equal(cancellationState(preview, Date.parse(preview.expires_at)), "expired");
  assert.equal(cancellationState({...preview, applied_at: preview.expires_at}), "applied");
});

test("API requests are same-origin and use an in-memory bearer with no browser credentials", async () => {
  let body;
  const fetcher = async (path, options) => {
    assert.equal(path, "/api/v1/conversations/test/turns");
    assert.equal(options.cache, "no-store");
    assert.equal(options.credentials, "omit");
    assert.equal(options.headers.Authorization, "Bearer fixture");
    body = JSON.parse(options.body);
    return new Response(JSON.stringify({detail: "rate_limited"}), {status: 429, headers: {"Retry-After": "2"}});
  };
  await assert.rejects(request("/conversations/test/turns", {
    method: "POST", body: {request_id: "same-on-retry"}, fetcher, token: "fixture",
  }), error => error instanceof ApiError && error.status === 429 && error.retryAt > Date.now());
  assert.equal(body.request_id, "same-on-retry");
  assert.equal(retryTime("2", 5000), 7000);
  assert.equal(retryTime("invalid", 5000), 0);
});

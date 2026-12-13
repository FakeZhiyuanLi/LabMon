// Run with: node --test tests/js/
import test from "node:test";
import assert from "node:assert/strict";
import { targetLabel } from "../../assets/js/settings.js";

test("notification targets name their webhook format", () => {
  assert.equal(targetLabel({ type: "webhook", to: "discord.com", format: "discord" }), "webhook (discord)");
  assert.equal(targetLabel({ type: "webhook", to: "hooks.example" }), "webhook");
  assert.equal(targetLabel({ type: "email", to: "smtp.example.com", ok: true }), "email");
});

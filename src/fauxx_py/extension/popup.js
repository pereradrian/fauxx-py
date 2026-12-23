"use strict";
const $ = (id) => document.getElementById(id), t = browser.i18n.getMessage;
let paused = false;

function show(s) {
  paused = s.paused;
  $("pairing").hidden = !!s.server;
  $("main").hidden = !s.server;
  $("state").textContent = t("state_" + s.state);
  $("server").textContent = s.server;
  $("count").textContent = t("count", String(s.done));
  $("problem").textContent = s.problem;
  $("pause").textContent = t(paused ? "resume" : "pause");
}
const send = async (message) => {
  const s = await browser.runtime.sendMessage(message);
  $("error").textContent = s.error ? t(s.error) : "";
  if (!s.error) show(s);
};
for (const id of ["howto", "pair", "forget"]) $(id).textContent = t(id);
$("pair").onclick = () => send({ type: "pair", code: $("code").value });
$("pause").onclick = () => send({ type: "pause", on: !paused });
$("forget").onclick = () => send({ type: "forget" });
send({ type: "status" });
setInterval(() => send({ type: "status" }), 2000);

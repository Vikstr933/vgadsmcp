"""MCP App for user-selected images and approval in the Claude conversation."""

import json
import os

from ads_mcp import meta_images as uploads

UPLOAD_URI = "ui://viks/meta-images.html"
CARD = r"""<!doctype html>
<html lang="sv">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Ladda upp bilder till Meta</title>
<style>
:root { color-scheme: light dark; font: 15px/1.5 var(--font-sans, system-ui), sans-serif; }
body { margin: 0; color: var(--color-text-primary, CanvasText); background: transparent; }
main { border: 1px solid var(--color-border-primary, GrayText); border-radius: 12px; padding: 1rem; }
h1 { margin: 0; font-size: 1.15rem; }
p { margin: .45rem 0 .85rem; }
label { display: block; margin: .65rem 0; }
input, button { font: inherit; max-width: 100%; }
input[type=text], button { padding: .4rem .65rem; }
button { cursor: pointer; }
ul { padding-left: 1.3rem; overflow-wrap: anywhere; }
[hidden] { display: none; }
</style>
</head>
<body>
<main>
  <h1>Ladda upp bilder till Meta</h1>
  <p id="status" role="status">Kontrollerar annonskontot.</p>
  <form id="approval" hidden>
    <p id="account"></p>
    <label>Välj upp till 10 JPG- eller PNG-bilder från datorn eller en synkad Drive-mapp.
      <input id="images" type="file" accept="image/jpeg,image/png" multiple required>
    </label>
    <ul id="selection" aria-label="Valda bilder"></ul>
    <label>Skriv Godkänn för att skicka de valda bilderna till det här annonskontots bildbibliotek.
      <input id="confirmation" type="text" autocomplete="off" required>
    </label>
    <button id="submit">Godkänn och ladda upp</button>
  </form>
  <ul id="receipts" aria-label="Bekräftade bilder"></ul>
</main>
<script>
const endpoint = __VIKS_UPLOAD_ENDPOINT__;
const byteLimit = 5 * 1024 * 1024;
const batchLimit = 20 * 1024 * 1024;
const account = document.getElementById("account");
const confirmation = document.getElementById("confirmation");
const form = document.getElementById("approval");
const images = document.getElementById("images");
const receipts = document.getElementById("receipts");
const selection = document.getElementById("selection");
const status = document.getElementById("status");
let plan = null;
let working = false;
let sequence = 0;
let lastHeight = 0;
const pending = new Map();

function send(message) {
  window.parent.postMessage({jsonrpc: "2.0", ...message}, "*");
}

function request(method, params) {
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error("Claude svarade inte."));
    }, 12000);
    pending.set(id, response => {
      clearTimeout(timer);
      if (response.error) reject(new Error("Claude kunde inte slutföra anropet."));
      else resolve(response.result);
    });
    send({id, method, params});
  });
}

function resultData(result) {
  if (result?.structuredContent) return result.structuredContent;
  try { return JSON.parse(result?.content?.find(item => item.type === "text")?.text); }
  catch { return null; }
}

function showPlan(result) {
  const value = resultData(result);
  if (result?.isError || value?.status !== "pending_approval" ||
      !/^[a-f0-9]{32}$/.test(value.plan_id) || !/^[1-9][0-9]{0,24}$/.test(value.account?.id)) {
    status.textContent = "Uppladdningen kunde inte förberedas. Läs verktygssvaret i chatten.";
    return;
  }
  if (plan) return;
  plan = {id: value.plan_id, accountId: value.account.id};
  account.textContent = `${value.account.name} · ${plan.accountId}`;
  form.hidden = false;
  status.textContent = "Granska kontot och välj bilderna.";
}

function fileList(element, names) {
  element.replaceChildren();
  for (const name of names) {
    const row = document.createElement("li");
    row.textContent = name;
    element.appendChild(row);
  }
}

images.addEventListener("change", () => {
  fileList(selection, Array.from(images.files, file => file.name));
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!event.isTrusted || !plan || working) return;
  const files = Array.from(images.files);
  if (!files.length || files.length > 10 || files.some(file => file.size > byteLimit) ||
      files.reduce((total, file) => total + file.size, 0) > batchLimit) {
    status.textContent = "Välj högst 10 bilder, 5 MiB per bild och 20 MiB totalt.";
    return;
  }
  if (confirmation.value.trim().toLocaleLowerCase("sv") !== "godkänn") {
    status.textContent = "Skriv Godkänn för att fortsätta.";
    return;
  }
  working = true;
  const submit = document.getElementById("submit");
  submit.disabled = true;
  images.disabled = true;
  confirmation.disabled = true;
  status.textContent = "Skickar bilderna till Meta. Låt kortet vara öppet.";
  let submitted = false;
  try {
    const proof = await request("tools/call", {
      name: "meta_images_app_ticket", arguments: {plan_id: plan.id}
    });
    const token = resultData(proof)?.upload_token;
    if (proof?.isError || !/^[a-f0-9]{64}$/.test(token || "")) throw new Error("Ingen uppladdningsbiljett.");
    const body = new FormData();
    body.append("confirm", confirmation.value);
    for (const file of files) body.append("images", file, file.name);
    submitted = true;
    const response = await fetch(`${endpoint}/${plan.id}`, {
      method: "POST", body, credentials: "omit", redirect: "error",
      headers: {Authorization: `Bearer ${token}`}
    });
    const result = await response.json();
    const count = result.uploaded?.length || 0;
    fileList(receipts, (result.uploaded || []).map(item => item.filename));
    status.textContent = `${count} bilder bekräftade av Meta.${result.message ? " " + result.message : ""}`;
  } catch {
    status.textContent = submitted ? "Kontrollera uppladdningens status innan du försöker igen." :
      "Claude kunde inte öppna uppladdningen. Försök igen eller be om en ny uppladdning i chatten.";
  }
  if (!submitted) {
    working = false;
    submit.disabled = images.disabled = confirmation.disabled = false;
    return;
  }
  form.hidden = true;
  try {
    await request("ui/message", {role: "user", content: [{type: "text",
      text: `Läs Viks uppladdningsstatus för ${plan.id} och visa vilka bilder Meta bekräftade.`}]});
  } catch {
    status.textContent += ` Be Claude läsa uppladdning ${plan.id}.`;
  }
});

window.addEventListener("message", event => {
  const message = event.data;
  if (event.source !== window.parent || message?.jsonrpc !== "2.0") return;
  if (!message.method && pending.has(message.id)) {
    const resolve = pending.get(message.id);
    pending.delete(message.id);
    resolve(message);
  } else if (message.method === "ui/notifications/tool-result") {
    showPlan(message.params);
  } else if (message.method === "ui/resource-teardown" || message.method === "ping") {
    send({id: message.id, result: {}});
  }
});

request("ui/initialize", {
  protocolVersion: "2026-01-26",
  appInfo: {name: "Viks Meta-bilder", version: "1.0.0"},
  appCapabilities: {availableDisplayModes: ["inline"]}
}).then(() => {
  send({method: "ui/notifications/initialized"});
  new ResizeObserver(() => {
    const height = Math.ceil(document.body.getBoundingClientRect().height);
    if (height === lastHeight) return;
    lastHeight = height;
    send({method: "ui/notifications/size-changed", params: {
      width: document.documentElement.clientWidth, height
    }});
  }).observe(document.body);
}).catch(() => { status.textContent = "Claude kunde inte visa uppladdningskortet."; });
</script>
</body>
</html>
"""


def register_meta_image_card(mcp):
    base_url = os.getenv(
        "GOOGLE_ADS_MCP_BASE_URL", "https://app.viksannonsverktyg.se"
    ).rstrip("/")
    endpoint = json.dumps(base_url + uploads.APP_PATH).replace("<", r"\u003c")

    @mcp.resource(
        UPLOAD_URI,
        mime_type="text/html;profile=mcp-app",
        app={
            "domain": uploads.claude_domain(base_url),
            "csp": {"connectDomains": [base_url]},
        },
    )
    def meta_image_upload_card() -> str:
        """Render the in-chat Meta image upload and approval card."""
        return CARD.replace("__VIKS_UPLOAD_ENDPOINT__", endpoint)

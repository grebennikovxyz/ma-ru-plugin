"use strict";
const get = id => document.getElementById(id);
const utf8 = new TextEncoder();
function decode(text) {
  return Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
}
function encode(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function showImap(email) {
  get("email").value = email;
  get("email").readOnly = Boolean(email);
  get("password").maxLength = 512;
  const preset = get("preset");
  get("mode").onchange = () => {
    const send = ["send", "read_send"].includes(get("mode").value);
    get("outgoing").hidden = !send;
    get("outgoing").disabled = preset.checked || !send;
  };
  for (const [prefix, tls, starttls] of [["", 993, 143], ["smtp_", 465, 587]]) {
    const security = get(prefix + "security");
    security.onchange = () => { get(prefix + "port").value = security.value === "tls" ? tls : starttls; };
  }
  preset.checked = true;
  preset.onchange = () => {
    const locked = preset.checked;
    get("password").value = get("login").value = "";
    get("password-label").textContent = locked ? "Пароль приложения Mail.ru" : "Пароль аккаунта";
    const help = get("app-password-help");
    if (help) help.hidden = !locked;
    get("incoming").disabled = locked;
    get("mode").onchange();
    for (const prefix of ["", "smtp_"]) {
      const host = get(prefix + "host");
      host.value = locked ? host.dataset.mailru : "";
      get(prefix + "security").value = "tls";
      get(prefix + "security").onchange();
    }
  };
  preset.onchange();
}

async function sealImap(id, publicKey, credentials) {
  const settings = {};
  if (get("preset").checked) {
    settings.preset = "mailru";
  } else {
    const fields = ["host", "port", "security", "login"];
    if (["send", "read_send"].includes(credentials[0])) fields.push("smtp_host", "smtp_port", "smtp_security");
    for (const name of fields) settings[name] = get(name).value;
  }
  const payload = utf8.encode(JSON.stringify([...credentials, get("email").value, settings]));
  const label = utf8.encode("Ma-Ru/1:" + id);
  const key = await crypto.subtle.generateKey({name:"AES-GCM", length:256}, true, ["encrypt"]);
  const raw = await crypto.subtle.exportKey("raw", key);
  const wrapped = await crypto.subtle.encrypt({name:"RSA-OAEP", label}, publicKey, raw);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const encrypted = await crypto.subtle.encrypt({name:"AES-GCM", iv, additionalData:label}, key, payload);
  const body = new Uint8Array(iv.length + encrypted.byteLength);
  body.set(iv);
  body.set(new Uint8Array(encrypted), iv.length);
  if (body.length > 6144) throw Error();
  return "MI1." + id + "." + encode(wrapped) + "." + encode(body);
}

async function start() {
  const fragment = location.hash.slice(1);
  if (!fragment) return;
  history.replaceState(null, "", location.pathname);
  if (fragment.length > 4096) throw Error();
  if (!fragment.startsWith("imap.")) throw Error();
  const {id,email,key,linux,mailruPreset,repo} = JSON.parse(new TextDecoder().decode(decode(fragment.slice(5))));
  if (repo !== "ma-ru-plugin" || mailruPreset !== true) throw Error();
  if (!/^[a-f0-9]{32}$/.test(id) || typeof email !== "string" || email.length > 254) throw Error();
  const publicKey = await crypto.subtle.importKey("spki", decode(key), {name:"RSA-OAEP",hash:"SHA-256"}, false, ["encrypt"]);
  if (publicKey.algorithm.modulusLength !== 3072) throw Error();
  showImap(email);
  get("status").textContent = email ? "Вы подключаете " + email : "Введите данные своего почтового сервера.";
  get("wizard").hidden = false;
  get("storage").hidden = linux !== true;
  get("encrypt").onclick = async () => {
    const value = get("password").value;
    const password = get("preset").checked ? value.trim() : value;
    if ([...get("wizard").querySelectorAll("input")].some(
      field => !field.closest("[hidden]") && !field.reportValidity()
    )) return;
    if (get("preset").checked && !/^[!-~]{1,128}$/.test(password)) {
      get("status").textContent = "Вставьте пароль внешнего приложения Mail.ru без пробелов.";
      return;
    }
    try {
      const credentials = [get("mode").value, password, linux === true && get("local").checked];
      get("code").value = await sealImap(id, publicKey, credentials);
      get("password").value = "";
      get("wizard").hidden = true;
      get("result").hidden = false;
      get("status").textContent = "Верните код в тот же личный чат в течение 10 минут с момента запроса.";
    } catch { get("status").textContent = "Браузеру не удалось зашифровать пароль. Откройте ссылку в современном браузере."; }
  };
  get("copy").onclick = async () => {
    try { await navigator.clipboard.writeText(get("code").value); get("copy").textContent = "Скопировано"; }
    catch { get("code").focus(); get("code").select(); }
  };
}
start().catch(() => { get("status").textContent = "Ссылка неполная или браузер не поддерживает шифрование. Запросите новую ссылку в личном чате."; });

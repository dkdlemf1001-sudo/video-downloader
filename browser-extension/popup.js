// 팝업: 지금 탭을 앱으로 보낸다
const $ = (id) => document.getElementById(id);
let tab = null;

function setStatus(app) {
  const st = $("status");
  st.classList.toggle("on", !!app);
  st.classList.toggle("off", !app);
  $("status-text").textContent = app ? `앱 연결됨${app.version ? " · v" + app.version : ""}` : "앱이 꺼져 있음 (보내면 켭니다)";
}

function setResult(text, ok) {
  const r = $("result");
  r.textContent = text || "";
  r.className = "result" + (text ? (ok === "info" ? " info" : ok ? " ok" : " bad") : "");
}

async function send(mode) {
  if (!tab) return;
  const btns = [$("send-video"), $("send-music")];
  btns.forEach((b) => (b.disabled = true));
  setResult("보내는 중…", true);
  const target = { url: tab.url, page: tab.url, title: tab.title || "", source: "popup" };
  const res = await chrome.runtime.sendMessage({ type: "send", target, mode });
  btns.forEach((b) => (b.disabled = false));
  if (res && res.ok && res.added === 0) {
    setStatus({ version: res.version });
    setResult(res.message || "이미 받거나 기다리는 영상입니다.", "info");
  } else if (res && res.ok) {
    setStatus({ version: res.version });
    setResult(mode === "music" ? "✓ 음원 받기에 넣었습니다" : "✓ 다운로드에 넣었습니다", true);
    setTimeout(() => window.close(), 1500);
  } else {
    setResult((res && res.error) || "보내지 못했습니다", false);
  }
}

function render(t) {
  tab = t;
  $("page-title").textContent = (tab && tab.title) || "(제목 없음)";
  try {
    $("page-host").textContent = tab && tab.url ? new URL(tab.url).host + new URL(tab.url).pathname : "";
  } catch (e) {
    $("page-host").textContent = "";
  }
  const okPage = tab && /^https?:\/\//i.test(tab.url || "");
  $("send-video").disabled = $("send-music").disabled = !okPage;
  setResult(okPage ? "" : "이 페이지는 보낼 수 없습니다 (영상이 있는 웹페이지에서 눌러 주세요).", false);
  return okPage;
}

(async () => {
  const [t] = await chrome.tabs.query({ active: true, currentWindow: true });
  const okPage = render(t);
  const { sendCookies = true } = await chrome.storage.local.get("sendCookies");
  $("send-cookies").checked = sendCookies;
  $("send-cookies").addEventListener("change", (e) => chrome.storage.local.set({ sendCookies: e.target.checked }));
  $("send-video").addEventListener("click", () => send("video"));
  $("send-music").addEventListener("click", () => send("music"));
  const st = await chrome.runtime.sendMessage({ type: "status" });
  setStatus(st && st.app);
  if (okPage) $("send-video").focus();
})();

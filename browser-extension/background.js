// 영상 다운로드 로더 연결 - 백그라운드 (Manifest V3 서비스 워커)
// 앱은 이 PC의 127.0.0.1:47321~47325에서 우리 확장의 요청만 받는다 (Origin 확인).
const PORTS = [47321, 47322, 47323, 47324, 47325];
const PROTOCOL_URL = "videodl://open"; // 앱을 켜기만 한다 (주소는 켜진 뒤 연결로 보낸다)

async function findApp(timeoutMs = 1200) {
  // 저장해 둔 포트부터 확인
  const { lastPort } = await chrome.storage.local.get("lastPort");
  const order = lastPort ? [lastPort, ...PORTS.filter((p) => p !== lastPort)] : PORTS;
  for (const port of order) {
    try {
      const ctl = new AbortController();
      const t = setTimeout(() => ctl.abort(), timeoutMs);
      const r = await fetch(`http://127.0.0.1:${port}/ping`, { signal: ctl.signal, cache: "no-store" });
      clearTimeout(t);
      if (!r.ok) continue;
      const j = await r.json();
      if (j && j.app === "video-downloader") {
        if (port !== lastPort) chrome.storage.local.set({ lastPort: port });
        return { port, version: j.version || "" };
      }
    } catch (e) {
      /* 이 포트에는 없음 */
    }
  }
  return null;
}

async function launchAndWait(maxMs = 25000) {
  // 앱이 꺼져 있으면 videodl:// 로 켠다 (처음 한 번 크롬이 '열기' 확인을 묻는다)
  const tab = await chrome.tabs.create({ url: PROTOCOL_URL, active: false }).catch(() => null);
  const until = Date.now() + maxMs;
  let app = null;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, 700));
    app = await findApp(600);
    if (app) break;
  }
  if (tab && tab.id) chrome.tabs.remove(tab.id).catch(() => {});
  return app;
}

function isHttp(u) {
  return typeof u === "string" && /^https?:\/\//i.test(u);
}

async function cookiesFor(urls) {
  const { sendCookies = true } = await chrome.storage.local.get("sendCookies");
  if (!sendCookies) return [];
  const seen = new Set();
  const out = [];
  for (const u of urls) {
    if (!isHttp(u)) continue;
    let list = [];
    try {
      list = await chrome.cookies.getAll({ url: u });
    } catch (e) {
      list = [];
    }
    for (const c of list) {
      const k = `${c.domain}\t${c.path}\t${c.name}`;
      if (seen.has(k)) continue;
      seen.add(k);
      out.push({
        name: c.name, value: c.value, domain: c.domain, path: c.path, secure: c.secure,
        httpOnly: c.httpOnly, hostOnly: c.hostOnly, session: c.session, expirationDate: c.expirationDate,
      });
      if (out.length >= 300) return out;
    }
  }
  return out;
}

// 보낼 주소 고르기: 링크 > 영상 요소의 실제 주소(blob이 아닐 때) > 페이지
function pickTarget(info, tab) {
  const page = (info && info.pageUrl) || (tab && tab.url) || "";
  if (info && isHttp(info.linkUrl)) return { url: info.linkUrl, page, source: "link", title: "" };
  if (info && (info.mediaType === "video" || info.mediaType === "audio") && isHttp(info.srcUrl))
    return { url: info.srcUrl, page, source: info.mediaType, title: (tab && tab.title) || "" };
  return { url: page, page, source: info && info.mediaType ? info.mediaType : "page", title: "" };
}

async function sendToApp(target, mode, { launch = true } = {}) {
  if (!isHttp(target.url)) {
    return { ok: false, error: "이 페이지는 보낼 수 없습니다 (http/https 주소만 됩니다)." };
  }
  let app = await findApp();
  if (!app && launch) app = await launchAndWait();
  if (!app) {
    return { ok: false, offline: true, error: "앱이 꺼져 있습니다. 영상 다운로드 로더를 켠 뒤 다시 눌러 주세요." };
  }
  const payload = {
    urls: [target.url],
    mode: mode === "music" ? "music" : "video",
    page_url: isHttp(target.page) ? target.page : "",
    title: target.title || "",
    user_agent: navigator.userAgent,
    source: target.source || "popup",
    cookies: await cookiesFor([target.url, target.page]),
  };
  try {
    const r = await fetch(`http://127.0.0.1:${app.port}/add`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      cache: "no-store",
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) return { ok: false, error: j.error || `앱이 거절했습니다 (${r.status})` };
    return { ok: true, ...j, version: app.version };
  } catch (e) {
    return { ok: false, error: "앱에 보내지 못했습니다: " + (e && e.message ? e.message : e) };
  }
}

function flashBadge(ok) {
  chrome.action.setBadgeBackgroundColor({ color: ok ? "#1a9b55" : "#d93a2f" });
  chrome.action.setBadgeText({ text: ok ? "✓" : "!" });
  setTimeout(() => chrome.action.setBadgeText({ text: "" }), 2500);
}

function notify(res, mode) {
  const dup = res.ok && res.added === 0;
  const title = dup ? "이미 대기열에 있습니다" : res.ok ? (mode === "music" ? "음원 받기에 넣었습니다" : "다운로드에 넣었습니다") : "보내지 못했습니다";
  const msg = res.ok ? (res.message || "영상 다운로드 로더 대기열에 넣었습니다.") : res.error;
  chrome.notifications.create({ type: "basic", iconUrl: "icons/icon128.png", title, message: msg || "" }, () => void chrome.runtime.lastError);
}

const MENU = [
  { id: "vd-video", title: "영상 다운로드 로더로 받기" },
  { id: "vd-music", title: "음원만 받기 (MP3 등)" },
];

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    for (const m of MENU) {
      chrome.contextMenus.create({ id: m.id, title: m.title, contexts: ["page", "link", "video", "audio"] });
    }
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const mode = info.menuItemId === "vd-music" ? "music" : "video";
  const res = await sendToApp(pickTarget(info, tab), mode);
  flashBadge(res.ok);
  notify(res, mode);
});

chrome.commands.onCommand.addListener(async (cmd, tab) => {
  if (cmd !== "send-video" && cmd !== "send-music") return;
  const mode = cmd === "send-music" ? "music" : "video";
  const t = tab || (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  const res = await sendToApp(pickTarget(null, t), mode);
  flashBadge(res.ok);
  notify(res, mode);
});

// 팝업과 주고받기
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg && msg.type === "status") {
    findApp().then((app) => reply({ app }));
    return true;
  }
  if (msg && msg.type === "send") {
    sendToApp(msg.target, msg.mode, { launch: true }).then((res) => {
      flashBadge(res.ok);
      reply(res);
    });
    return true;
  }
  return false;
});

// 테스트에서 서비스 워커로 직접 부를 수 있게
self.vd = { findApp, sendToApp, pickTarget, cookiesFor };

import { DOMAINS, PAGES } from "./platforms.js";

// 撒豆只在「从日常浏览器导入」打开时监听其中一个端口。
const PORTS = [17871, 17872, 17873, 17874];
const button = document.getElementById("send");
const status = document.getElementById("status");

function show(text, tone = "") {
  status.textContent = text;
  status.className = tone;
}

async function post(port, path, body, timeout) {
  const res = await fetch(`http://127.0.0.1:${port}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(timeout),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "撒豆没有收下，请重试");
  return data;
}

async function findSadou() {
  for (const port of PORTS) {
    try {
      const data = await post(port, "/sadou/ping", {}, 1500);
      if (data.app === "sadou") return port;
    } catch {
      // 这个端口不是撒豆，试下一个
    }
  }
  return null;
}

async function readCookies() {
  const lists = await Promise.all([
    ...DOMAINS.map((domain) => chrome.cookies.getAll({ domain })),
    ...PAGES.map((url) => chrome.cookies.getAll({ url })),
  ]);
  return lists.flat();
}

// 个别平台把登录信息放在页面里，只有打开着的页面才读得到。
async function readPages() {
  const origins = {};
  const tabs = await chrome.tabs.query({
    url: [...DOMAINS.map((d) => `https://*.${d}/*`), ...PAGES.map((p) => `${p}*`)],
  });
  await Promise.all(
    tabs.map(async (tab) => {
      try {
        const [hit] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => [location.origin, Object.entries(localStorage)],
        });
        if (hit?.result) origins[hit.result[0]] = hit.result[1];
      } catch {
        // 页面不让读就跳过，Cookie 仍会发送
      }
    }),
  );
  return origins;
}

function browserName() {
  const brands = (navigator.userAgentData?.brands ?? []).map((b) => b.brand).join(" ");
  if (/Edge/.test(brands)) return "Edge";
  if (/Brave/.test(brands)) return "Brave";
  return "Chrome";
}

button.addEventListener("click", async () => {
  button.disabled = true;
  show("正在发送…");
  try {
    const port = await findSadou();
    if (port === null) {
      show("没有找到撒豆。请先在撒豆里点「导入登录」→「从日常浏览器导入」，再回来点发送。", "error");
      return;
    }
    const [cookies, origins] = await Promise.all([readCookies(), readPages()]);
    await post(port, "/sadou/login", { browser: browserName(), cookies, origins }, 15000);
    show("已发送。回到撒豆，勾选要导入的账号。", "ok");
  } catch (error) {
    show(error instanceof Error ? error.message : "发送失败，请重试", "error");
  } finally {
    button.disabled = false;
  }
});

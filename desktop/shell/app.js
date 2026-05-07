const statusText = document.querySelector("#status-text");
const hintText = document.querySelector("#hint-text");

function setStatus(status, hint) {
  statusText.textContent = status;
  hintText.textContent = hint;
}

async function boot() {
  const invoke = window.__TAURI__?.core?.invoke;
  if (!invoke) {
    setStatus("TAURI MISSING", "当前页面需要在 Tauri Desktop 壳里运行。");
    return;
  }

  try {
    setStatus("STARTING", "正在检查本地 Fish Exchange server。");
    const spawned = await invoke("ensure_server");
    setStatus(
      spawned ? "SERVER READY" : "SERVER DETECTED",
      spawned ? "已启动本地 server，正在切换到 compact 终端。" : "检测到现有 server，正在切换到 compact 终端。"
    );
    window.location.replace("http://127.0.0.1:8765/?desktop=tauri&view=compact");
  } catch (error) {
    console.error(error);
    setStatus("BOOT FAILED", "Fish Exchange Desktop 启动失败。请先手动运行 fish_exchange.py serve。");
  }
}

boot();

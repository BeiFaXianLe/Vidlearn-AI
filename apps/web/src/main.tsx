import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

// 注册 Service Worker（PWA：离线外壳 + 推送）
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((e) => {
      // 注册失败不影响正常使用（例如非 HTTPS 环境）
      console.warn("Service Worker 注册失败:", e);
    });
  });
}

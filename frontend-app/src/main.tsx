/**
 * main.tsx — 前端入口（包 #35）
 *
 * - 挂载 App 到 index.html 的 #root。
 * - 引入全局样式 styles.css（暗色交易主题）。
 * - PWA Service Worker 注册模块（包 #37 产出）存在时才动态加载，
 *   缺失时静默跳过，不影响开发与普通浏览器运行。
 */

import './styles.css';
import './theme-gold.css';
import './theme-future.css';
import './theme-nightdesk.css';
import './theme-mobile.css';
import './pages/nightdesk-terminal.css';
import './owner-v20.css';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { registerServiceWorker } from './sw-register';

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('index.html is missing the #root mount element');
}

createRoot(rootEl).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

void registerServiceWorker();

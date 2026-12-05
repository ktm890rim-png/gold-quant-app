/**
 * InstallPrompt.tsx — PWA 安装引导组件（包 #37 / #38）
 *
 * - Android / 桌面 Chrome/Edge：捕获 `beforeinstallprompt` 事件，显示
 *   「安装到主屏幕」按钮，点击后调起系统安装弹窗；用户接受/拒绝后自动隐藏。
 * - iOS Safari：没有 `beforeinstallprompt`，改为显示中文图文步骤卡：
 *   点底部分享按钮 →「添加到主屏幕」→「添加」。仅在 Safari 且未以
 *   standalone 模式运行时显示（iOS Chrome 等第三方浏览器无法安装 PWA，
 *   会提示改用 Safari 打开）。
 * - 已安装（standalone / display-mode: standalone）时永不显示。
 * - 可关闭：点 × 后写入 localStorage，7 天内不再打扰；用户仍可从浏览器
 *   菜单手动安装。
 *
 * 用法：<InstallPrompt /> 直接挂在 App 根部即可，无必填 props。
 */

import { useCallback, useEffect, useState } from "react";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/** Chromium's non-standard beforeinstallprompt event. */
interface BeforeInstallPromptEvent extends Event {
  readonly platforms: string[];
  readonly userChoice: Promise<{
    outcome: "accepted" | "dismissed";
    platform: string;
  }>;
  prompt(): Promise<void>;
}

declare global {
  interface Window {
    __goldQuantDeferredInstallPrompt?: BeforeInstallPromptEvent | null;
  }
  interface Navigator {
    /** iOS Safari legacy standalone flag. */
    standalone?: boolean;
  }
}

// ---------------------------------------------------------------------------
// Detection helpers (exported for tests / reuse)
// ---------------------------------------------------------------------------

const DISMISS_KEY = "gold-quant-pwa-install-dismissed-at";
const DISMISS_TTL_MS = 7 * 24 * 60 * 60 * 1000; // 7 days

export function isStandalone(): boolean {
  if (typeof window === "undefined") return false;
  if (window.matchMedia?.("(display-mode: standalone)").matches) return true;
  if (window.matchMedia?.("(display-mode: fullscreen)").matches) return true;
  return (
    typeof navigator !== "undefined" && navigator.standalone === true
  );
}

export function isIOS(): boolean {
  if (typeof navigator === "undefined") return false;
  const ua = navigator.userAgent || "";
  if (/iPhone|iPad|iPod/i.test(ua)) return true;
  // iPadOS 13+ reports a Mac UA; detect via touch support.
  return (
    navigator.platform === "MacIntel" &&
    typeof navigator.maxTouchPoints === "number" &&
    navigator.maxTouchPoints > 1
  );
}

export function isIOSSafari(): boolean {
  if (!isIOS()) return false;
  const ua = navigator.userAgent || "";
  // Exclude in-app webviews and third-party iOS browsers (Chrome=FxiOS/CriOS,
  // Edge=EdgiOS) — only real Safari can "Add to Home Screen".
  if (/CriOS|FxiOS|EdgiOS|OPiOS|mercury/i.test(ua)) return false;
  return /Safari/i.test(ua) || /AppleWebKit/i.test(ua);
}

export function isAndroid(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Android/i.test(navigator.userAgent || "");
}

function wasRecentlyDismissed(): boolean {
  try {
    const raw = window.localStorage.getItem(DISMISS_KEY);
    if (!raw) return false;
    const at = Number(raw);
    return Number.isFinite(at) && Date.now() - at < DISMISS_TTL_MS;
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export interface InstallPromptProps {
  /** Optional extra style for the outer card. */
  style?: React.CSSProperties;
  /** Called after the user accepts the native install prompt. */
  onInstalled?: () => void;
}

export default function InstallPrompt({
  style,
  onInstalled,
}: InstallPromptProps): JSX.Element | null {
  const [deferredPrompt, setDeferredPrompt] =
    useState<BeforeInstallPromptEvent | null>(null);
  const [visible, setVisible] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [showIOS, setShowIOS] = useState(false);

  useEffect(() => {
    if (isStandalone()) return;
    if (wasRecentlyDismissed()) return;

    // iOS Safari: no event to wait for — show the manual-steps card.
    if (isIOS()) {
      setShowIOS(true);
      setVisible(true);
      return;
    }

    // Android / desktop Chromium: wait for the browser's install offer.
    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      const bip = event as BeforeInstallPromptEvent;
      window.__goldQuantDeferredInstallPrompt = bip;
      setDeferredPrompt(bip);
      setVisible(true);
    };
    const onAppInstalled = () => {
      window.__goldQuantDeferredInstallPrompt = null;
      setDeferredPrompt(null);
      setVisible(false);
      onInstalled?.();
    };

    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onAppInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onAppInstalled);
    };
    // onInstalled is intentionally not a dep: listeners register once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const dismiss = useCallback(() => {
    setVisible(false);
    try {
      window.localStorage.setItem(DISMISS_KEY, String(Date.now()));
    } catch {
      /* private mode — dismissal just won't persist */
    }
  }, []);

  const handleInstallClick = useCallback(async () => {
    const promptEvent =
      deferredPrompt ?? window.__goldQuantDeferredInstallPrompt ?? null;
    if (!promptEvent) {
      setVisible(false);
      return;
    }
    setInstalling(true);
    try {
      await promptEvent.prompt();
      const choice = await promptEvent.userChoice;
      if (choice.outcome === "accepted") {
        onInstalled?.();
        setVisible(false);
      } else {
        dismiss();
      }
    } catch {
      /* prompt() throws if reused — treat as dismissed */
      dismiss();
    } finally {
      window.__goldQuantDeferredInstallPrompt = null;
      setDeferredPrompt(null);
      setInstalling(false);
    }
  }, [deferredPrompt, dismiss, onInstalled]);

  if (!visible) return null;
  if (isStandalone()) return null;

  const cardStyle: React.CSSProperties = {
    position: "fixed",
    left: 12,
    right: 12,
    bottom: 12,
    zIndex: 999,
    maxWidth: 520,
    margin: "0 auto",
    background: "#111827",
    border: "1px solid #374151",
    borderRadius: 14,
    boxShadow: "0 12px 32px rgba(0,0,0,0.45)",
    padding: "14px 16px",
    color: "#e5e7eb",
    fontFamily: "system-ui, -apple-system, sans-serif",
    ...style,
  };

  return (
    <div style={cardStyle} role="dialog" aria-label="安装应用到主屏幕">
      <button
        type="button"
        onClick={dismiss}
        aria-label="关闭安装提示"
        style={{
          position: "absolute",
          top: 8,
          right: 10,
          width: 28,
          height: 28,
          borderRadius: "50%",
          border: "none",
          background: "transparent",
          color: "#9ca3af",
          fontSize: 18,
          lineHeight: 1,
          cursor: "pointer",
        }}
      >
        ×
      </button>

      <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
        <div
          aria-hidden
          style={{
            width: 44,
            height: 44,
            borderRadius: 10,
            background: "#f59e0b",
            color: "#111827",
            fontWeight: 900,
            fontSize: 20,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            flexShrink: 0,
          }}
        >
          Au
        </div>
        <div style={{ minWidth: 0, paddingRight: 18 }}>
          <div style={{ fontWeight: 700, fontSize: 15, color: "#f9fafb" }}>
            把黄金量化添加到主屏幕
          </div>
          <div style={{ fontSize: 13, color: "#9ca3af", marginTop: 3 }}>
            安装后像原生 App 一样打开：全屏、离线可看界面，行情数据仍实时联网获取。
          </div>
        </div>
      </div>

      {showIOS ? (
        <div style={{ marginTop: 12, fontSize: 14, lineHeight: 1.7 }}>
          {isIOSSafari() ? (
            <ol style={{ margin: 0, paddingLeft: 20, color: "#d1d5db" }}>
              <li>
                点击 Safari 底部工具栏的
                <strong style={{ color: "#f9fafb" }}>「分享」按钮</strong>
                （方框向上箭头图标）；
              </li>
              <li>
                在菜单里向下滑动，选择
                <strong style={{ color: "#f9fafb" }}>「添加到主屏幕」</strong>；
              </li>
              <li>
                点击右上角
                <strong style={{ color: "#f9fafb" }}>「添加」</strong>
                ，桌面上就会出现黄金量化图标。
              </li>
            </ol>
          ) : (
            <p style={{ margin: 0, color: "#d1d5db" }}>
              当前浏览器无法直接安装。请先用
              <strong style={{ color: "#f9fafb" }}> Safari </strong>
              打开本页面，再点底部分享按钮 →「添加到主屏幕」。
            </p>
          )}
          <button
            type="button"
            onClick={dismiss}
            style={{
              marginTop: 10,
              padding: "8px 16px",
              borderRadius: 8,
              border: "1px solid #4b5563",
              background: "transparent",
              color: "#e5e7eb",
              fontSize: 14,
              cursor: "pointer",
            }}
          >
            知道了
          </button>
        </div>
      ) : (
        <div style={{ marginTop: 12, display: "flex", gap: 10, flexWrap: "wrap" }}>
          <button
            type="button"
            onClick={() => void handleInstallClick()}
            disabled={installing}
            style={{
              padding: "10px 18px",
              borderRadius: 9,
              border: "none",
              background: "#f59e0b",
              color: "#111827",
              fontWeight: 800,
              fontSize: 14,
              cursor: installing ? "wait" : "pointer",
            }}
          >
            {installing ? "正在调起安装…" : "安装到主屏幕"}
          </button>
          <button
            type="button"
            onClick={dismiss}
            style={{
              padding: "10px 14px",
              borderRadius: 9,
              border: "1px solid #4b5563",
              background: "transparent",
              color: "#d1d5db",
              fontSize: 14,
              cursor: "pointer",
            }}
          >
            稍后再说
          </button>
          {isAndroid() && (
            <span style={{ fontSize: 12, color: "#6b7280", alignSelf: "center" }}>
              也可在浏览器菜单 ⋮ 中选择「添加到主屏幕」
            </span>
          )}
        </div>
      )}
    </div>
  );
}

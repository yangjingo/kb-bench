import { useLayoutEffect, useRef, useState } from "react";

const threshold = 64;
const turnOffset = 24;

// 在工具的长输出里向上翻页时，外层会话仍可跟随新消息。
function scrollingInside(target: EventTarget | null, root: HTMLElement) {
  let node = target instanceof Element ? target : null;
  while (node && node !== root) {
    if (node.scrollTop > 0 && /^(auto|scroll)$/.test(getComputedStyle(node).overflowY)) return true;
    node = node.parentElement;
  }
  return false;
}

export function useChatcnStickToBottom() {
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const spacerRef = useRef<HTMLDivElement>(null);
  const [isAtBottom, setAtBottom] = useState(true);
  const [isFar, setFar] = useState(false);
  const [unread, setUnread] = useState(0);
  const resume = useRef<() => void>();

  useLayoutEffect(() => {
    const el = scrollRef.current!;
    const content = contentRef.current!;
    const spacer = spacerRef.current!;
    const nativeAnchoring = CSS.supports("overflow-anchor", "auto");
    const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
    const maxTop = () => Math.max(0, el.scrollHeight - el.clientHeight);
    const distance = () => maxTop() - el.scrollTop;
    const offset = (node: Element) => node.getBoundingClientRect().top - el.getBoundingClientRect().top;
    let sticky = true;
    let lastTop = 0;
    let lastHeight = el.scrollHeight;
    let written: number | undefined;
    let anchor: HTMLElement | null = null;
    let reading: { node: Element; top: number } | undefined;
    let touchY = 0;
    let frame = 0;

    function write(top: number) {
      el.scrollTop = top;
      written = lastTop = el.scrollTop;
    }

    function sync() {
      const gap = distance();
      setAtBottom(gap <= threshold);
      setFar(gap > el.clientHeight);
      if (gap <= threshold) setUnread(0);
      // 不支持原生滚动锚定的浏览器用首个可见消息保持阅读位置。
      if (nativeAnchoring || sticky) return;
      const top = el.getBoundingClientRect().top;
      const node = Array.from(content.children).find(child => child.getBoundingClientRect().bottom > top);
      reading = node && { node, top: offset(node) };
    }

    function release() {
      cancelAnimationFrame(frame);
      frame = 0;
      sticky = false;
    }

    // 按实际帧间隔跟随仍在增长的内容。大幅跳转和减少动态效果时直接定位。
    function follow(instant = false) {
      sticky = true;
      if (instant || reducedMotion.matches) {
        cancelAnimationFrame(frame);
        frame = 0;
        write(maxTop());
        sync();
        return;
      }
      if (frame) return;
      let last = performance.now();
      function step(now: number) {
        const gap = distance();
        if (Math.abs(gap) < 1) {
          frame = 0;
          write(maxTop());
          sync();
          return;
        }
        const dt = Math.max(0, Math.min(64, now - last));
        last = now;
        const move = gap * (1 - Math.exp(-dt / 70));
        write(el.scrollTop + (Math.abs(move) < 1 ? Math.sign(gap) : move));
        frame = requestAnimationFrame(step);
      }
      frame = requestAnimationFrame(step);
    }
    resume.current = () => follow();

    // 新一轮提问靠近视口顶部，回答变长时逐渐消耗下方留白。
    function fitSpacer() {
      if (!anchor) return;
      const height = anchor.getBoundingClientRect().top + el.clientHeight
        - content.getBoundingClientRect().bottom - turnOffset;
      const needed = Math.max(0, Math.ceil(height));
      spacer.style.height = `${needed}px`;
      if (!needed) anchor = null;
    }

    function onScroll() {
      const top = el.scrollTop;
      const clamped = distance() < 1 && el.scrollHeight < lastHeight;
      if (written === undefined || Math.abs(top - written) >= 1.5) {
        if (top < lastTop - 0.5 && !clamped) release();
        else if (top >= lastTop && distance() <= threshold) sticky = true;
      }
      written = undefined;
      lastTop = top;
      lastHeight = el.scrollHeight;
      sync();
    }

    function onWheel(event: WheelEvent) {
      if (event.deltaY < 0 && el.scrollTop > 0 && !scrollingInside(event.target, el)) release();
    }
    function onTouchStart(event: TouchEvent) {
      touchY = event.touches[0]?.clientY ?? 0;
    }
    function onTouchMove(event: TouchEvent) {
      const y = event.touches[0]?.clientY ?? 0;
      if (y - touchY > 4 && !scrollingInside(event.target, el)) release();
      touchY = y;
    }
    function onKeyDown(event: KeyboardEvent) {
      if (["ArrowUp", "PageUp", "Home"].includes(event.key) || (event.key === " " && event.shiftKey)) release();
    }

    const resize = new ResizeObserver(() => {
      fitSpacer();
      if (sticky && !frame && Math.abs(distance()) >= 1) {
        follow(distance() > el.clientHeight);
      } else if (!sticky && reading?.node.isConnected) {
        const delta = offset(reading.node) - reading.top;
        if (Math.abs(delta) > 0.5) write(el.scrollTop + delta);
      }
      lastHeight = Math.max(lastHeight, el.scrollHeight);
      sync();
    });
    resize.observe(el);
    resize.observe(content);

    // 消息始终是 content 的直接子节点。正文更新、光标和折叠面板无需触发此观察器。
    const messages = new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (!(node instanceof HTMLElement) || node.dataset.slot !== "message") continue;
          if (node.dataset.role === "user") {
            anchor = node;
            fitSpacer();
            follow();
          } else if (!sticky) {
            setUnread(count => count + 1);
          }
        }
      }
    });
    messages.observe(content, { childList: true });

    const listeners = new AbortController();
    const options = { signal: listeners.signal, passive: true };
    el.addEventListener("scroll", onScroll, options);
    el.addEventListener("wheel", onWheel, options);
    el.addEventListener("touchstart", onTouchStart, options);
    el.addEventListener("touchmove", onTouchMove, options);
    el.addEventListener("keydown", onKeyDown, options);
    follow(true);

    return () => {
      release();
      listeners.abort();
      resize.disconnect();
      messages.disconnect();
      resume.current = undefined;
    };
  }, []);

  return { scrollRef, contentRef, spacerRef, isAtBottom, isFar, unread, scrollToBottom: () => resume.current?.() };
}

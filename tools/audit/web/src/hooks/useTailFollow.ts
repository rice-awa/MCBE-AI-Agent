import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

/** 距底部多少像素内算「在尾部」。 */
const BOTTOM_SLACK = 24;

export interface TailFollow {
  follow: boolean;
  setFollow: (on: boolean) => void;
  scrollToBottom: () => void;
}

/**
 * 跟随尾部：内容变化且处于跟随时滚到底；用户向上滚（wheel 或 scroll）立即暂停；
 * 滚回底部自动恢复。
 *
 * 传元素本身（`useState` + callback ref）而不是 RefObject：视图切换时滚动容器会
 * 挂载 / 卸载，RefObject 的 `.current` 变化不会触发 effect 重跑。
 * `contentKey` 变了就认为有新内容。
 */
export function useTailFollow(el: HTMLElement | null, contentKey: unknown): TailFollow {
  const [follow, setFollow] = useState(true);
  // 定位到接近底部的历史步骤时，浏览器稍后发送的 scroll 不是用户主动回到底部。
  const pausedTop = useRef<number | null>(null);
  const followRef = useRef(follow);
  followRef.current = follow;

  const scrollToBottom = useCallback(() => {
    if (el) el.scrollTop = el.scrollHeight;
  }, [el]);

  // 新内容到达：只在跟随时才滚，放到布局后同一帧
  useLayoutEffect(() => {
    if (followRef.current) scrollToBottom();
  }, [contentKey, scrollToBottom]);

  useEffect(() => {
    if (!el) return;
    const onScroll = () => {
      if (pausedTop.current === el.scrollTop) return;
      pausedTop.current = null;
      setFollow(el.scrollTop + el.clientHeight >= el.scrollHeight - BOTTOM_SLACK);
    };
    const onWheel = (event: WheelEvent) => {
      if (event.deltaY < 0) setFollow(false);
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    el.addEventListener("wheel", onWheel, { passive: true });
    return () => {
      el.removeEventListener("scroll", onScroll);
      el.removeEventListener("wheel", onWheel);
    };
  }, [el]);

  const setFollowAndScroll = useCallback(
    (on: boolean) => {
      pausedTop.current = on ? null : el?.scrollTop ?? null;
      setFollow(on);
      if (on) scrollToBottom();
    },
    [el, scrollToBottom],
  );

  return { follow, setFollow: setFollowAndScroll, scrollToBottom };
}

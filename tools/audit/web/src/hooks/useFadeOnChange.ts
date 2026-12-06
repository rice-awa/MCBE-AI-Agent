import { useEffect, useRef, useState } from "react";

/**
 * 内容 key 变化时返回一个「先瞬时隐藏、再淡入」的 class 名（空串 = 不隐藏）。
 *
 * 为什么是 transition 而不是 keyframes：tab 切换 / 步骤切换 / 投影切换都可能被
 * 快速重复触发，keyframes 每次重挂载都会重放一遍整段；这里只让 `opacity` 从 0
 * 过渡到 1，被打断时也不会跳。
 *
 * 隐藏态带 `transition: none`——内容在不可见时换掉，不做「旧内容淡出」，
 * 读起来是一次交叉淡入。首次挂载不淡入（打开抽屉已经有滑入在动）。
 */
export function useFadeOnChange(key: string): string {
  const [hidden, setHidden] = useState(false);
  const prev = useRef(key);

  useEffect(() => {
    if (prev.current === key) return;
    prev.current = key;
    setHidden(true);
    // 双 rAF：等隐藏态真正画出一帧再开始淡入，否则浏览器把两次写合并成一帧，看不到过渡。
    let second = 0;
    const first = window.requestAnimationFrame(() => {
      second = window.requestAnimationFrame(() => setHidden(false));
    });
    return () => {
      window.cancelAnimationFrame(first);
      window.cancelAnimationFrame(second);
    };
  }, [key]);

  return hidden ? " is-fading" : "";
}

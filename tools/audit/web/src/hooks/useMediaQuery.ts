import { useEffect, useState } from "react";

/** 响应式断点：窄屏时侧栏 / inspector 变成覆盖层。 */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);

  useEffect(() => {
    const media = window.matchMedia(query);
    const onChange = () => setMatches(media.matches);
    setMatches(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [query]);

  return matches;
}

/** 布局断点（与 styles/app.css 的媒体查询保持一致）。 */
export const NARROW_INSPECTOR = "(max-width: 1180px)";
export const NARROW_SIDE = "(max-width: 860px)";

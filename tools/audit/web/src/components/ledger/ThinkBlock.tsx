/**
 * 思考行展开后的正文块。
 *
 * 折叠 / 展开**不做动画**（design.md §7：高频交互瞬时切换），所以这里只有条件渲染，
 * 没有 height 过渡。
 */
interface ThinkBlockProps {
  /** 供行上的 `aria-controls` 指向。 */
  id?: string;
  text: string;
}

export function ThinkBlock({ id, text }: ThinkBlockProps) {
  return (
    <div className="audit-think" id={id} aria-label="思考过程">
      {text}
    </div>
  );
}

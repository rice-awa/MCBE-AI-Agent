interface EmptyStateProps {
  title: string;
  hint?: string;
}

/** 列表 / 详情的空态与加载态。 */
export function EmptyState({ title, hint }: EmptyStateProps) {
  return (
    <div className="audit-empty audit-empty--block">
      <div className="audit-empty__title">{title}</div>
      {hint ? <div className="audit-empty__hint">{hint}</div> : null}
    </div>
  );
}

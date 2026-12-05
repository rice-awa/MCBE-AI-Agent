import { Empty } from "antd";
import type { ReactNode } from "react";

interface EmptyStateProps {
  title: string;
  description?: ReactNode;
  children?: ReactNode;
}

export function EmptyState({ title, description, children }: EmptyStateProps) {
  return (
    <div className="empty-pane">
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description={
          <div className="empty-copy">
            <div className="empty-title">{title}</div>
            {description ? <div className="empty-desc">{description}</div> : null}
          </div>
        }
      >
        {children}
      </Empty>
    </div>
  );
}

export function HintBox({ children }: { children: ReactNode }) {
  return <div className="hint-box">{children}</div>;
}

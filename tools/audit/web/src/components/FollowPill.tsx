import { DownOutlined } from "@ant-design/icons";

interface FollowPillProps {
  show: boolean;
  onClick: () => void;
}

/**
 * 向上滚动暂停跟随后出现的「跟随尾部」按钮。
 * 始终挂载、只切 class：出现 / 消失走 opacity + translateY 的 transition
 * （可能被快速重复触发，所以不用 keyframes）。
 */
export function FollowPill({ show, onClick }: FollowPillProps) {
  return (
    <button
      type="button"
      className={`audit-follow-pill${show ? " audit-follow-pill--show" : ""}`}
      onClick={onClick}
      aria-hidden={!show}
      tabIndex={show ? 0 : -1}
    >
      <DownOutlined />
      跟随尾部
    </button>
  );
}

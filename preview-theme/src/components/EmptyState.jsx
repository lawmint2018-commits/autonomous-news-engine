export default function EmptyState({ label, text, action }) {
  return (
    <div className="empty-state" role="status">
      <p className="empty-label">{label}</p>
      <p className="empty-text">{text}</p>
      {action}
    </div>
  );
}

// One body block (§6.2): string → <p>; {type:'h'} → <h2>;
// {type:'quote'} → red-left-border blockquote; anything else → nothing.
export default function BodyBlock({ block }) {
  if (typeof block === 'string') {
    if (!block.trim()) return null;
    return <p>{block}</p>;
  }
  if (!block || typeof block !== 'object') return null;
  if (block.type === 'h') {
    return <h2>{block.text}</h2>;
  }
  if (block.type === 'quote') {
    return (
      <blockquote>
        <p>{block.text}</p>
        {block.by && <cite>{block.by}</cite>}
      </blockquote>
    );
  }
  return null;
}

export default function Skeleton() {
  return (
    <div className="skeleton" aria-busy="true" aria-label="Loading USNews7">
      <div className="sk sk-bar" />
      <div className="sk sk-ticker" />
      <div className="shell">
        <div className="sk sk-rail" />
        <div className="content">
          <p className="sk-label">LOADING THE WIRE…</p>
          <span className="sk sk-h1" />
          <span className="sk sk-h1 sk-h1b" />
          <span className="sk sk-dek" />
          <span className="sk sk-hero" />
          {[0, 1, 2, 3, 4].map((i) => (
            <div className="sk-row" key={i}>
              <span className="sk sk-time" />
              <span className="sk sk-line" />
              <span className="sk sk-thumb" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

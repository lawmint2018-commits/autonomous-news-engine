import { RiverItem } from '../components/Stories.jsx';
import { BookmarkIcon } from '../components/Icons.jsx';
import { useApp } from '../lib/store.jsx';
import { to } from '../lib/router.js';

export default function Saved({ data }) {
  const { saved } = useApp();
  const stories = saved.map((id) => data.byId[id]).filter(Boolean);

  return (
    <div className="saved-page wrap">
      <title>Saved stories | USNews7</title>
      <header className="saved-head">
        <h1>Saved stories</h1>
        <p>{stories.length ? `${stories.length} ${stories.length === 1 ? 'story' : 'stories'}, kept on this device.` : 'Stories you save are kept on this device.'}</p>
      </header>
      {stories.length ? (
        <div className="section-river">
          {stories.map((s) => (
            <RiverItem key={s.id} story={s} />
          ))}
        </div>
      ) : (
        <div className="empty">
          <BookmarkIcon width={28} height={28} />
          <p className="empty-title">Nothing saved yet</p>
          <p>Use Save on any story to read it later. It will appear here.</p>
          <a className="btn-primary" href={to.home}>Go to today’s top stories</a>
        </div>
      )}
    </div>
  );
}

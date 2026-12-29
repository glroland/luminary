import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { thumbnailUrl } from "../api/client.js";

// Distance from one thumbnail to the next: its width plus the gap
// (styles.css's .photo-modal-filmstrip-item).
const ITEM_PITCH = 60;

// Thumbnails rendered on each side of the strip's middle -- enough to fill a
// very wide pane. The window follows the scroll, so any photo can be reached.
const RADIUS = 20;

// The photo reel under the viewer's image: the open photo's neighbours, which
// can be scrolled without opening anything by dragging with the secondary
// button (right button, or a two-finger press on a Mac trackpad) or with the
// wheel / a two-finger swipe. Clicking a thumbnail opens it.
export default function Filmstrip({ photos, photoIndex, onSelect }) {
  const currentId = photos[photoIndex].id;
  // How far the strip is scrolled from the open photo, in pixels; positive is
  // towards later photos.
  const [scroll, setScroll] = useState(0);
  const [dragging, setDragging] = useState(false);
  const stripRef = useRef(null);

  const clamp = (value) =>
    Math.min((photos.length - 1 - photoIndex) * ITEM_PITCH, Math.max(-photoIndex * ITEM_PITCH, value));
  // The window/wheel listeners outlive renders, so they clamp through a ref.
  const clampRef = useRef(clamp);
  clampRef.current = clamp;

  // Opening another photo brings the strip back to it.
  useLayoutEffect(() => setScroll(0), [currentId]);

  const position = clamp(scroll);
  const offset = Math.round(position / ITEM_PITCH);
  const center = photoIndex + offset;
  const start = Math.max(0, center - RADIUS);
  const end = Math.min(photos.length, center + RADIUS + 1);
  // Blank space standing in for photos past either end of the list, so the
  // middle item stays in the middle and dragging never jumps.
  const before = RADIUS - (center - start);
  const after = RADIUS - (end - 1 - center);

  // Attached by hand: React's wheel listeners are passive, and without
  // preventDefault a sideways swipe can navigate the browser back.
  useEffect(() => {
    const strip = stripRef.current;
    function handleWheel(event) {
      event.preventDefault();
      const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
      const pixels = event.deltaMode === 1 ? delta * ITEM_PITCH : delta;
      setScroll((value) => clampRef.current(clampRef.current(value) + pixels));
    }
    strip.addEventListener("wheel", handleWheel, { passive: false });
    return () => strip.removeEventListener("wheel", handleWheel);
  }, []);

  const dragRef = useRef(null);
  const endDragRef = useRef(() => {});
  useEffect(() => () => endDragRef.current(), []);

  function handleMouseDown(event) {
    if (event.button !== 2) return;
    event.preventDefault();
    endDragRef.current();
    dragRef.current = { x: event.clientX, from: position };
    setDragging(true);

    // Windows opens the context menu on release, over whatever is under the
    // cursor by then, so it is swallowed window-wide until just after.
    const suppressMenu = (menuEvent) => {
      menuEvent.preventDefault();
      menuEvent.stopPropagation();
    };
    const handleMove = (moveEvent) => {
      // The button was released somewhere that sent no mouseup.
      if (!(moveEvent.buttons & 2)) {
        finish();
        return;
      }
      const { x, from } = dragRef.current;
      setScroll(clampRef.current(from - (moveEvent.clientX - x)));
    };
    const finish = () => {
      window.removeEventListener("mousemove", handleMove);
      window.removeEventListener("mouseup", finish);
      setTimeout(() => window.removeEventListener("contextmenu", suppressMenu, true), 0);
      endDragRef.current = () => {};
      setDragging(false);
    };
    window.addEventListener("contextmenu", suppressMenu, true);
    window.addEventListener("mousemove", handleMove);
    window.addEventListener("mouseup", finish);
    endDragRef.current = finish;
  }

  return (
    <div
      ref={stripRef}
      className={`photo-modal-filmstrip${dragging ? " photo-modal-filmstrip-dragging" : ""}`}
      onMouseDown={handleMouseDown}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div className="photo-modal-filmstrip-track" style={{ transform: `translateX(${offset * ITEM_PITCH - position}px)` }}>
        {before > 0 && <span className="photo-modal-filmstrip-spacer" style={{ width: before * ITEM_PITCH - 4 }} />}
        {photos.slice(start, end).map((candidate) => (
          <button
            key={candidate.id}
            type="button"
            className={`photo-modal-filmstrip-item${candidate.id === currentId ? " photo-modal-filmstrip-item-current" : ""}`}
            onClick={() => onSelect(candidate)}
            aria-label={`View ${candidate.filename}`}
            aria-current={candidate.id === currentId ? "true" : undefined}
          >
            <img
              src={thumbnailUrl(candidate.id, candidate.rotation, candidate.checksum)}
              alt=""
              loading="lazy"
              draggable={false}
            />
          </button>
        ))}
        {after > 0 && <span className="photo-modal-filmstrip-spacer" style={{ width: after * ITEM_PITCH - 4 }} />}
      </div>
    </div>
  );
}

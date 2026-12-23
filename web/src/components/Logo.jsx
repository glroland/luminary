import { useEffect, useState } from "react";
// Bundled (not a system font) so the cursive looks the same on every
// machine -- system cursive faces vary wildly by OS. Only the one weight
// and the Latin subset the wordmark actually uses.
import "@fontsource/dancing-script/latin-700.css";
// Pre-rendered fire (bin/render-logo-flames.py), a seamless loop and one
// frame of it.
import flamesLoop from "../assets/logo-flames.webp";
import flamesStill from "../assets/logo-flames-still.webp";

// The Luminary mark and wordmark: a luminaria -- a paper-bag lantern with a
// candle inside, light spilling through a star cut into its face -- next
// to the name, lettered as if it were alight.
//
// Inline SVG rather than an image file so the wordmark's colours can come
// from the theme tokens (styles.css's --logo-* custom properties); the
// lantern itself is the same warm palette in both themes. LanternArt is
// shared artwork: public/favicon.svg is a hand-kept copy of it (a favicon
// can't import a component), so change both together.
export function LanternArt() {
  return (
    <>
      <defs>
        <radialGradient id="logo-halo" cx="50%" cy="55%" r="50%">
          <stop offset="0%" stopColor="#ffc24a" stopOpacity="0.75" />
          <stop offset="55%" stopColor="#ff9d2e" stopOpacity="0.22" />
          <stop offset="100%" stopColor="#ff9d2e" stopOpacity="0" />
        </radialGradient>
        {/* Brightest low in the bag, where the candle sits. */}
        <radialGradient id="logo-paper" cx="50%" cy="82%" r="85%">
          <stop offset="0%" stopColor="#fffbe0" />
          <stop offset="30%" stopColor="#ffdc73" />
          <stop offset="70%" stopColor="#f6a534" />
          <stop offset="100%" stopColor="#d9731c" />
        </radialGradient>
        <linearGradient id="logo-paper-side" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#a8500f" />
          <stop offset="100%" stopColor="#d98324" />
        </linearGradient>
      </defs>
      <circle className="app-logo-halo" cx="36" cy="46" r="36" fill="url(#logo-halo)" />
      <ellipse cx="38" cy="73.5" rx="27" ry="3.2" fill="#ffb347" opacity="0.4" />
      {/* The bag's side panel, then its front face with a pinked top edge. */}
      <path d="M56 22 L62 18.5 L62 69 L56 73 Z" fill="url(#logo-paper-side)" />
      <path
        d="M16 22 L20 17 L24 22 L28 17 L32 22 L36 17 L40 22 L44 17 L48 22 L52 17 L56 22 L56 73 L16 73 Z"
        fill="url(#logo-paper)"
      />
      {/* A crease down the front, as on a folded paper bag. */}
      <path d="M36 22 L36 73" stroke="#c9701f" strokeWidth="0.6" opacity="0.35" />
      {/* Cut-outs the candlelight shines through. */}
      <g fill="#fffdf0">
        <path d="M36 31 Q37.6 42.4 49 44 Q37.6 45.6 36 57 Q34.4 45.6 23 44 Q34.4 42.4 36 31 Z" />
        <circle cx="24" cy="30" r="1.7" />
        <circle cx="48" cy="30" r="1.7" />
        <circle cx="24" cy="61" r="1.7" />
        <circle cx="48" cy="61" r="1.7" />
      </g>
    </>
  );
}

// Where the flame frames sit, in logo units. The renderer draws its fire
// around WORDMARK_PROPS' lettering within this rectangle, so keep the three
// (and SplashScreen.kt in the Android app) in step.
const FLAME_FRAME = { x: 72, y: -24, width: 256, height: 108 };

// Dancing Script (SIL Open Font License), a joined cursive.
//
// y is the text baseline, chosen so the capital "L" is vertically centred
// on the lantern: the bag runs from y=17 to y=73 (centre 45). At this size
// this face's "L" inks from 39.7 units above the baseline to 4.8 below it
// (canvas measureText's actualBoundingBoxAscent/Descent), so its middle is
// 17.5 above the baseline. Re-measure if the bag, the font, or the size
// changes.
//
// Widened with textLength/lengthAdjust rather than letter-spacing: spacing
// out a joined script breaks the strokes connecting its letters, whereas
// this stretches the glyphs themselves (about 12% wider than the font's
// natural ~200 units here), so the joins stay intact. x leaves a clear gap
// after the bag's right edge (x=62).
const WORDMARK_PROPS = {
  x: 88,
  y: 62.5,
  textLength: 224,
  lengthAdjust: "spacingAndGlyphs",
  fontFamily: "'Dancing Script', cursive",
  fontSize: 55,
  fontWeight: 700,
};

// How often to look again while thumbnails on screen are still arriving.
const SETTLE_POLL_MS = 250;

// Lazy images further down never load, so only the ones in view are waited for.
function thumbnailsPending() {
  return [...document.querySelectorAll(".photo-card-media img")].some((img) => {
    const rect = img.getBoundingClientRect();
    return !img.complete && rect.bottom > 0 && rect.top < window.innerHeight;
  });
}

// The loop is by far the largest file on the page (1.5 MB), so the still frame
// is shown first and the loop is only fetched once `animate` is set and the
// thumbnails on screen have arrived: on a slow line it would compete with them.
export default function Logo({ animate = true }) {
  // An animated image can't be paused by CSS the way styles.css's
  // prefers-reduced-motion block stills everything else, so someone who has
  // asked for less motion gets a single frame of the fire instead.
  const still =
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const [loopReady, setLoopReady] = useState(false);

  useEffect(() => {
    if (still || !animate || loopReady) return undefined;
    let timer;
    let loader;
    function start() {
      if (thumbnailsPending()) {
        timer = setTimeout(start, SETTLE_POLL_MS);
        return;
      }
      // Downloaded in full before the swap, so the fire never blinks out.
      loader = new window.Image();
      loader.onload = () => setLoopReady(true);
      loader.src = flamesLoop;
    }
    timer = setTimeout(start, 0);
    return () => {
      clearTimeout(timer);
      if (loader) loader.onload = null;
    };
  }, [still, animate, loopReady]);

  return (
    <svg className="app-logo" viewBox="0 0 320 80" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Luminary">
      <defs>
        {/* Hot at the base of the letters, cooling toward their tops. */}
        <linearGradient id="logo-wordmark" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" className="app-logo-text-from" />
          <stop offset="100%" className="app-logo-text-to" />
        </linearGradient>
      </defs>
      <LanternArt />
      {/* The fire behind, then the crisp, readable lettering over it. */}
      <image {...FLAME_FRAME} className="app-logo-flames" href={!still && loopReady ? flamesLoop : flamesStill} aria-hidden="true" />
      <text {...WORDMARK_PROPS} className="app-logo-text" fill="url(#logo-wordmark)">
        Luminary
      </text>
    </svg>
  );
}

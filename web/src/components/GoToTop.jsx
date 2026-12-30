import { useEffect, useState } from "react";

// Appears at the top right once the page header has scrolled out of view, as
// the quick way back up. Only scrolls: filters, albums and search results stay.
export default function GoToTop({ headerRef }) {
  const [shown, setShown] = useState(false);

  useEffect(() => {
    function update() {
      const header = headerRef.current;
      setShown(window.scrollY > 0 && header !== null && header.getBoundingClientRect().bottom <= 0);
    }
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [headerRef]);

  if (!shown) return null;

  return (
    <button
      type="button"
      className="go-to-top"
      onClick={() => window.scrollTo(0, 0)}
    >
      Go to Top
    </button>
  );
}

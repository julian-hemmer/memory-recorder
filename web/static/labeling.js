// Keyboard labeling on the timeline: j/k move, v = right, t/p/x = the true label, o = transcript.
(() => {
  let current = null;          // id of the selected card
  let advanceFrom = null;      // card just labeled: move to the next one once htmx has swapped it

  const cards = () => [...document.querySelectorAll("article.seg")];

  function select(card) {
    document.querySelectorAll("article.seg.current").forEach((c) => c.classList.remove("current"));
    if (!card) return;
    card.classList.add("current");
    current = card.id;
    card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function move(step) {
    const list = cards();
    if (!list.length) return;
    const i = list.findIndex((c) => c.id === current);
    select(list[i < 0 ? 0 : Math.min(list.length - 1, Math.max(0, i + step))]);
  }

  function press(selector, advance) {
    const card = current && document.getElementById(current);
    if (!card) return move(0);
    const el = card.querySelector(selector);
    if (!el || el.disabled) return;
    if (advance) advanceFrom = card.id;
    el.click();
  }

  const keys = {
    j: () => move(1), ArrowDown: () => move(1),
    k: () => move(-1), ArrowUp: () => move(-1),
    v: () => press("button.fb-btn", true),
    t: () => press(".fb-choices button.work", true),
    p: () => press(".fb-choices button.personal", true),
    x: () => press(".fb-choices button.unclear", true),
    o: () => press('[id^="tr-"] a', false),
  };

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest("input, textarea, select, [contenteditable]")) return;
    const action = keys[e.key];
    if (!action) return;
    e.preventDefault();
    action();
  });

  document.addEventListener("click", (e) => {
    const card = e.target.closest("article.seg");
    if (card && card.id !== current) select(card);
  });

  document.addEventListener("htmx:afterSettle", () => {
    // outerHTML swaps replace the card: restore the highlight, then advance if a label was just given
    const card = current && document.getElementById(current);
    if (card) card.classList.add("current");
    if (advanceFrom && document.getElementById(advanceFrom)) {
      current = advanceFrom;
      advanceFrom = null;
      move(1);
    }
  });
})();
